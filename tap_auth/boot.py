"""Auth boot section — config-time readers + boot-phase application (req-tap-auth-boot).

Two responsibilities, deliberately split by when they run:

  * **Settings-time readers** (``providers_for_settings`` / ``initial_admins_for_settings``
    / ``local_password_enabled_from_profile``) read the boot profile's ``auth``
    section from disk with NO Django model imports, so ``tap/settings.py`` can
    populate ``TAP_AUTH_PROVIDERS`` etc. at import time. One declarative source
    (the profile) feeds both the running server's settings and the boot command.

  * **Boot-phase application** (``apply_auth_boot_section``) runs inside the boot
    ``auth`` phase (after capabilities/groups/actors/initial-admin sync): it
    validates the section against tap_auth's schema fragment, runs each provider's
    self-tests (live for a deploy boot — req-tap-auth-providers-6), enforces the
    Django deploy posture, and enforces the last-admin invariant (boot must not
    converge to zero active human tap_admin unless break-glass is declared).

Secrets are never in the profile — providers reference an auth-scoped secret by
key (req-tap-auth-providers-3).
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from tap.boot_naming import profile_path
from tap.jsonfiles import JsonFileError, load_json_file, validate_json
from tap.preboot import env_var_name, resolve_var

logger = logging.getLogger(__name__)

Echo = Callable[[str], None]

_FRAGMENT_PATH = Path(__file__).resolve().parent / "schemas" / "auth-boot-section.schema.json"


class AuthBootError(Exception):
    """Raised when the auth boot section is invalid or its application must abort."""


# --------------------------------------------------------------------------- #
# settings-time readers (no model imports)
# --------------------------------------------------------------------------- #


def _profile_path(profile_id: str) -> Path:
    # Computed from this file's location (repo_root/tap_auth/boot.py →
    # repo_root/boot/) rather than settings.BASE_DIR: the settings-time readers
    # run DURING tap.settings import, where the lazy django.conf.settings object
    # is still mid-initialization and BASE_DIR is not yet accessible through it.
    # This also keeps the module a clean settings-time dependency with no reach
    # into tap_boot.
    repo_root = Path(__file__).resolve().parent.parent
    return profile_path(repo_root / "boot", profile_id)


def read_auth_section(profile_id: str) -> dict[str, Any]:
    """Return the raw ``auth`` section of ``boot/<profile_id>.boot.json`` ({} if absent).

    Tolerant by design — a malformed profile is the boot command's problem to
    surface loudly; settings-time reading must not crash the process on a bad
    file. Returns {} on any read/parse problem (logged).
    """
    if not profile_id:
        return {}
    path = _profile_path(profile_id)
    if not path.is_file():
        return {}
    try:
        data = load_json_file(path)
    except JsonFileError as exc:
        logger.warning("[2f1e] could not read auth section from %s: %s", path, exc)
        return {}
    section = data.get("auth")
    return section if isinstance(section, dict) else {}


def providers_for_settings(profile_id: str) -> list[dict[str, Any]]:
    """Provider config dicts for ``TAP_AUTH_PROVIDERS`` from the profile's auth section."""
    providers = read_auth_section(profile_id).get("providers")
    return providers if isinstance(providers, list) else []


def initial_admins_for_settings(profile_id: str) -> list[str]:
    """Initial-admin emails for ``TAP_AUTH_INITIAL_ADMINS`` from the profile."""
    admins = read_auth_section(profile_id).get("initial_admins")
    return admins if isinstance(admins, list) else []


SECTION: Final = "auth"
AGENT_OAUTH_BLOCK: Final = "agent_oauth"
_KEY_PREFIX: Final = f"{AGENT_OAUTH_BLOCK}__"
KEY_ENABLED: Final = "enabled"
KEY_ACCESS_LIFETIME: Final = "access_token_lifetime_seconds"
KEY_REFRESH_LIFETIME: Final = "refresh_token_lifetime_seconds"
KEY_SIGNING_KEY: Final = "signing_key_ref"
#: What the boot record holds in place of a value that was refused: the value itself is never written.
UNUSABLE_VALUE: Final = "(unusable value, not recorded)"
#: The four agent authorization server settings on the ladder (req-boot-variable-resolution).
AGENT_OAUTH_KEYS: Final[tuple[str, ...]] = (KEY_ENABLED, KEY_ACCESS_LIFETIME, KEY_REFRESH_LIFETIME, KEY_SIGNING_KEY)
_LIFETIME_KEYS: Final = (KEY_ACCESS_LIFETIME, KEY_REFRESH_LIFETIME)
#: A setting's former name -> its name now. Refused wherever it appears, never read as the new one
#: (req-boot-variable-resolution-10; owner ruling Q215a, 2026-12-17: scanners read a ``*_secret``
#: field holding a string as a credential, though this one only names a secret).
RETIRED_KEYS: Final[dict[str, str]] = {"signing_key_secret": KEY_SIGNING_KEY}

_TRUE_WORDS: Final = ("true", "1", "yes", "on")
_FALSE_WORDS: Final = ("false", "0", "no", "off")
_INTEGER: Final = re.compile(r"[0-9]+")
# The same pattern the schema holds the record's value to.
_SECRET_KEY_NAME: Final = re.compile(r"[a-z][a-z0-9-]*")


def agent_oauth_ladder_key(name: str) -> str:
    """The ladder key of one agent authorization server setting (``agent_oauth__enabled``)."""
    return f"{_KEY_PREFIX}{name}"


@dataclass(frozen=True)
class AgentOAuth:
    """The agent authorization server's four settings as resolved, each with the layer it came from."""

    #: Only the settings some layer set with a usable value; a setting no layer set is absent, never defaulted.
    values: dict[str, Any]
    #: ``env``, ``profile`` or ``default`` (unset) for each of the four.
    source: dict[str, str]
    #: Why the settings cannot be used as resolved. Empty when every supplied value is usable and
    #: the server is off, or on and complete.
    problems: tuple[str, ...]
    #: The settings a layer supplied with a value that was refused. Such a value is in ``values``
    #: nowhere and in no problem text; ``source`` still says which layer gave it.
    unusable: tuple[str, ...] = ()

    @property
    def enabled(self) -> bool:
        return self.values.get(KEY_ENABLED) is True

    @property
    def serving(self) -> bool:
        """On, with both lifetimes and the signing key stated and usable as values."""
        return self.enabled and not self.problems


def _where(name: str) -> str:
    return f"{env_var_name(SECTION, agent_oauth_ladder_key(name))} or the record's auth.agent_oauth.{name}"


def _from_env(name: str, raw: Any) -> Any:
    """An environment value in the type the record would hold; unchanged when it does not read as one."""
    text = str(raw).strip()
    if name == KEY_ENABLED:
        if text.lower() in _TRUE_WORDS:
            return True
        return False if text.lower() in _FALSE_WORDS else text
    if name in _LIFETIME_KEYS:
        if _INTEGER.fullmatch(text):
            try:
                return int(text)
            except ValueError:  # past Python's int-digit limit: kept as text, so it is refused below
                return text
        return text
    return text


def _value_problem(name: str, value: Any) -> str | None:
    """Why ``value`` is not one this setting takes, or None. The text never repeats the value."""
    if name == KEY_ENABLED:
        if isinstance(value, bool):
            return None
        return f"not one of {', '.join((*_TRUE_WORDS, *_FALSE_WORDS))}"
    if name in _LIFETIME_KEYS:
        return None if type(value) is int and value >= 1 else "not a whole number of seconds, 1 or more"
    if isinstance(value, str) and _SECRET_KEY_NAME.fullmatch(value):
        return None
    return "not the name of a secret (lower case letters, digits, '-')"


def retired_setting_problems(section: dict[str, Any] | None) -> list[str]:
    """One refusal per former setting name still in use, by the record or the environment.

    Each names the old place and the new one and never the value (req-boot-variable-resolution-10).
    An empty environment value is unset, as everywhere on the ladder.
    """
    raw_block = (section or {}).get(AGENT_OAUTH_BLOCK)
    block = raw_block if isinstance(raw_block, dict) else {}
    problems: list[str] = []
    for old, new in RETIRED_KEYS.items():
        if old in block:
            problems.append(
                f"the record's auth.{AGENT_OAUTH_BLOCK}.{old} was renamed auth.{AGENT_OAUTH_BLOCK}.{new}; rename it in the record"
            )
        old_env = env_var_name(SECTION, agent_oauth_ladder_key(old))
        if os.environ.get(old_env, "").strip():
            new_env = env_var_name(SECTION, agent_oauth_ladder_key(new))
            problems.append(f"{old_env} was renamed {new_env}; set that instead")
    return problems


def agent_oauth_from_section(section: dict[str, Any] | None) -> AgentOAuth:
    """Resolve ``auth.agent_oauth`` through the environment over the record, setting by setting.

    The environment names follow the one rule: ``TAP_BOOT_AUTH__AGENT_OAUTH__ENABLED``,
    ``…__ACCESS_TOKEN_LIFETIME_SECONDS``, ``…__REFRESH_TOKEN_LIFETIME_SECONDS`` and
    ``…__SIGNING_KEY_REF``. The running server reads these, so no flag is accepted for them
    (req-boot-variable-resolution-6). The last rung is absent: nothing is defaulted, and a server
    that is on with a lifetime or the key unset by every layer is a problem, not a guess
    (req-tap-auth-oauth-lifetimes-1). Settings and the boot both call this, so they cannot disagree.

    Every value a layer supplies is checked, with the server on or off; only being stated at all
    depends on the server being on. A value that is not one the setting takes is a problem, is never
    read as on, and is kept nowhere (``unusable`` names the setting). The signing key is a name in
    the ``auth`` secret scope; the secret itself stays the record's to declare.
    """
    raw_block = (section or {}).get(AGENT_OAUTH_BLOCK)
    block = raw_block if isinstance(raw_block, dict) else {}
    flat = {agent_oauth_ladder_key(name): block[name] for name in AGENT_OAUTH_KEYS if name in block}
    values: dict[str, Any] = {}
    source: dict[str, str] = {}
    unusable: list[str] = []
    # A former name is refused first, with the server on or off, so it is never mistaken for unset.
    problems: list[str] = retired_setting_problems(section)
    for name in AGENT_OAUTH_KEYS:
        resolved = resolve_var(SECTION, agent_oauth_ladder_key(name), profile_section=flat, default=None)
        source[name] = resolved.source
        if resolved.source == "default":
            continue
        value = _from_env(name, resolved.value) if resolved.source == "env" else resolved.value
        # Every supplied value is checked, server on or off. One that fails is dropped here and
        # never repeated: a key pasted where its name belongs must reach no message and no record.
        problem = _value_problem(name, value)
        if problem:
            unusable.append(name)
            layer = "the environment" if resolved.source == "env" else "the record"
            problems.append(f"{_where(name)}, set by {layer}, is {problem}")
        else:
            values[name] = value

    if values.get(KEY_ENABLED) is True:
        for name in (*_LIFETIME_KEYS, KEY_SIGNING_KEY):
            if source[name] == "default":
                problems.append(f"the server is enabled but {_where(name)} is not stated")
    return AgentOAuth(values, source, tuple(problems), tuple(unusable))


def record_agent_oauth(section: dict[str, Any] | None, record_variable: Callable[[str, str, Any, str], None]) -> None:
    """Hand each agent authorization server setting some layer set to ``record_variable``, with its source.

    A setting no layer set is not recorded. The signing key entry is the secret's name, never key
    material: a value that was refused is recorded as `UNUSABLE_VALUE` with its source, never as
    given, because it may be a key pasted where its name belongs (req-boot-variable-resolution-9).
    """
    resolved = agent_oauth_from_section(section)
    for name in AGENT_OAUTH_KEYS:
        if name in resolved.values:
            record_variable(SECTION, agent_oauth_ladder_key(name), resolved.values[name], resolved.source[name])
        elif name in resolved.unusable:
            record_variable(SECTION, agent_oauth_ladder_key(name), UNUSABLE_VALUE, resolved.source[name])


def idp_jwt_for_settings(profile_id: str) -> list[dict[str, Any]]:
    """The ``auth.idp_jwt`` issuers for ``TAP_IDP_JWT_ISSUERS`` (req-tap-auth-idp-jwt), else ``[]``.

    Tolerant like the other settings-time readers: an entry missing a stated field is left out here and
    logged, and ``manage.py boot`` refuses the record loudly (``check_idp_jwt``). Nothing is defaulted.
    """
    from tap.jsonfiles import JsonFileError, load_schema, validate_json
    from tap_auth.idp_jwt import ISSUER_KEYS

    raw = read_auth_section(profile_id).get("idp_jwt")
    if not isinstance(raw, list):
        return []
    # Each entry is validated against the boot schema's own issuer definition, types included, not only
    # for its keys (review-mop-up tap#1998, finding b): an ill-typed entry such as `scopes: null` would
    # make tap_auth.idp_jwt.issuers() raise while classifying every Bearer header, OAuth's included.
    item_schema = load_schema(_FRAGMENT_PATH)["properties"]["idp_jwt"]["items"]
    kept = []
    for entry in raw:
        try:
            validate_json(entry, item_schema, source="auth.idp_jwt")
        except JsonFileError:
            logger.warning("[7c42] an auth.idp_jwt issuer is not valid and is not trusted; boot refuses the record")
            continue
        kept.append({key: entry[key] for key in ISSUER_KEYS})
    return kept


def lockdown_for_settings(profile_id: str) -> dict[str, Any]:
    """``auth.only_provider`` and ``auth.passkeys_enabled`` for settings (req-tap-auth-saml-lockdown).

    Tolerant like the other settings-time readers; ``manage.py boot`` refuses a record that names
    ``only_provider`` without stating every other door (``check_lockdown``). ``passkeys_enabled`` unstated means
    passkeys stay on, as before the field existed, and is allowed only when no ``only_provider`` is named.
    """
    section = read_auth_section(profile_id)
    only = section.get("only_provider")
    passkeys = section.get("passkeys_enabled")
    named = only if isinstance(only, str) and only else None
    # Under only_provider an unstated door is closed, never open: boot refuses such a record (check_lockdown), and
    # this reader fails closed too should anything serve without that boot (AI review, PR# 2017 - tap).
    return {
        "only_provider": named,
        "passkeys_enabled": passkeys if isinstance(passkeys, bool) else named is None,
    }


def providers_allowed_beside(providers: list[dict[str, Any]], only_provider: str | None) -> list[dict[str, Any]]:
    """The providers that serve: all of them, or, under ``only_provider``, it and those stating ``also_allowed: true``.

    A provider left out builds no allauth app, so its login, callback and SAML routes answer 404 and no page
    offers it (req-tap-auth-saml-lockdown-2).
    """
    if not only_provider:
        return providers
    return [p for p in providers if p.get("id") == only_provider or p.get("also_allowed") is True]


def serving_section(section: dict[str, Any]) -> dict[str, Any]:
    """``section`` with only the providers that serve (:func:`providers_allowed_beside`), for the boot steps that
    must not act on a provider without routes: record links and the last-admin path."""
    providers = list(section.get("providers") or [])
    return {**section, "providers": providers_allowed_beside(providers, section.get("only_provider"))}


def check_lockdown(section: dict[str, Any]) -> None:
    """Refuse an ``only_provider`` record that leaves any other door unstated (req-tap-auth-saml-lockdown-1, Q85c)."""
    only = section.get("only_provider")
    if not only:
        return
    providers = [p for p in section.get("providers") or [] if isinstance(p, dict)]
    named = [p for p in providers if p.get("id") == only]
    if not named or named[0].get("type") != "saml":
        raise AuthBootError(f"auth.only_provider {only!r} must name a saml provider in auth.providers")
    unstated = [key for key in ("local_password_enabled", "passkeys_enabled") if key not in section]
    unstated += [f"providers[{p.get('id')}].also_allowed" for p in providers if p.get("id") != only and "also_allowed" not in p]
    if unstated:
        raise AuthBootError(f"auth.only_provider is {only!r}, so every other sign-in method must be stated: {unstated}")


def agent_oauth_for_settings(profile_id: str) -> dict[str, Any]:
    """The effective ``auth.agent_oauth`` settings when they ENABLE the agent authorization server, else ``{}``.

    req-tap-auth-oauth-server: an install where no layer enables the server has no authorization
    server. Tolerant like the other settings-time readers: a server that is enabled but lacks a
    stated lifetime or signing key is returned as ``{}`` here (so the server stays off) and refused
    loudly by ``manage.py boot``; nothing is defaulted (req-tap-auth-oauth-lifetimes-1; owner
    ruling 2026-12-06, Q3a). The values ride the ladder (`agent_oauth_from_section`).
    """
    resolved = agent_oauth_from_section(read_auth_section(profile_id))
    for problem in resolved.problems:
        logger.warning("[7c41] agent authorization server stays off: %s", problem)
    if not resolved.serving:
        return {}
    return {name: resolved.values[name] for name in AGENT_OAUTH_KEYS}


# The role a bare ``initial_admins`` email is sugar for (kept as a literal here so
# this settings-time reader needs no import of the role registry, which pulls in
# Django/capabilities and is not safe mid-settings-import — mirrors the providers
# split). The schema enum + boot-phase validation are the real grantable guard.
# TAP-KNOWN-DUPE(admin-role): the in-Django source is tap_auth/roles.py ADMIN_ROLE —
# this settings-time copy exists because of the import boundary above. Every other
# site in this module derives from THIS constant, never the bare literal.
_ADMIN_ROLE = "tap_admin"


def initial_grants_for_settings(profile_id: str) -> dict[str, list[str]]:
    """Effective email -> roles grant map for ``TAP_AUTH_INITIAL_GRANTS``.

    Reads the profile's ``initial_grants`` and folds ``initial_admins`` into it as
    ``{email: ["tap_admin"]}``, so the two declarative sources collapse to ONE map
    the adapter applies at login. Emails are normalized (stripped + lowercased);
    roles for an email that appears in both sources are unioned (order-stable).

    Tolerant by design (settings-time): malformed entries are skipped, not fatal —
    the boot command validates the section against the schema and enforces the
    grantable-role guard loudly. No role-registry import here (see ``_ADMIN_ROLE``).
    """
    return merge_initial_grants(read_auth_section(profile_id))


def merge_initial_grants(section: dict[str, Any]) -> dict[str, list[str]]:
    """Pure merge of an auth section's ``initial_grants`` + ``initial_admins`` into
    one normalized email -> roles map (the testable core of
    :func:`initial_grants_for_settings`). Emails stripped + lowercased; roles
    unioned order-stably; malformed entries skipped (tolerant — boot validates)."""
    merged: dict[str, list[str]] = {}

    def _add(email: object, role: object) -> None:
        if not isinstance(email, str) or not isinstance(role, str):
            return
        key = email.strip().lower()
        if not key:
            return
        roles = merged.setdefault(key, [])
        if role not in roles:
            roles.append(role)

    raw_grants = section.get("initial_grants")
    if isinstance(raw_grants, dict):
        for email, role_list in raw_grants.items():
            if isinstance(role_list, list):
                for role in role_list:
                    _add(email, role)
    raw_admins = section.get("initial_admins")
    if isinstance(raw_admins, list):
        for email in raw_admins:
            _add(email, _ADMIN_ROLE)
    return merged


def local_password_enabled_from_profile(profile_id: str) -> bool:
    """Whether local password auth is enabled (default True when unset)."""
    section = read_auth_section(profile_id)
    only = section.get("only_provider")
    # Unstated under only_provider is closed, never open (boot refuses it; this reader fails closed regardless).
    return bool(section.get("local_password_enabled", not (isinstance(only, str) and only)))


def read_profile_kind(profile_id: str) -> str | None:
    """Return the profile's top-level ``profile_kind`` classification, or ``None``.

    ``None`` when the profile id is empty, the file is absent/unreadable, or the field
    is unset — i.e. **unclassified**. Fail-closed guards (the dev-passkey import gate,
    req-tap-auth-passkey-dev-bootstrap-4) treat ``None`` and any non-``dev_local`` value
    as "not permitted" and refuse; only an EXPLICIT allowlisted value permits.

    Reads the profile JSON directly (no ``tap_boot`` import — this stays a leaf-level
    reader, mirroring :func:`read_auth_section`, and avoids a sideways app dependency).
    Tolerant: any read/parse problem yields ``None`` (fail closed), logged.
    """
    if not profile_id:
        return None
    path = _profile_path(profile_id)
    if not path.is_file():
        return None
    try:
        data = load_json_file(path)
    except JsonFileError as exc:
        logger.warning("[3821] could not read profile_kind from %s: %s", path, exc)
        return None
    kind = data.get("profile_kind")
    return kind if isinstance(kind, str) else None


# --------------------------------------------------------------------------- #
# boot-phase application
# --------------------------------------------------------------------------- #


def validate_auth_section(section: dict[str, Any]) -> None:
    """Validate an auth section against the tap_auth schema fragment. Raises
    AuthBootError on any violation (malformed config fails boot loudly).

    A former setting name is refused before the schema runs, naming its new name, rather than as
    an unexpected property (req-boot-variable-resolution-10)."""
    retired = retired_setting_problems(section)
    if retired:
        raise AuthBootError("agent authorization server: " + "; ".join(retired))
    try:
        validate_json(section, _FRAGMENT_PATH, source="auth section")
    except JsonFileError as exc:
        raise AuthBootError(str(exc)) from exc


def check_agent_oauth(section: dict[str, Any], *, echo: Echo) -> AgentOAuth:
    """Refuse agent authorization server settings that cannot serve, and load the signing key now.

    Works on the effective settings (`agent_oauth_from_section`), so a value the environment
    supplied is checked exactly as the record's is. A server that is on with a lifetime or the key
    unset, or a value that is not usable, aborts boot naming the setting and both places it can be
    set (req-tap-auth-oauth-lifetimes-1). A missing, unreadable, non-RSA or undersized key aborts
    boot, dev and deploy alike, naming the secret and the problem, never key material (PR #1796
    review; owner ruling Q11a: named loudly until it is minted).
    """
    resolved = agent_oauth_from_section(section)
    if resolved.problems:
        raise AuthBootError("agent authorization server: " + "; ".join(resolved.problems))
    if not resolved.enabled:
        return resolved
    from tap_auth.idp_adapter import SigningKeyError, load_signing_key_pem

    key = str(resolved.values[KEY_SIGNING_KEY])
    try:
        load_signing_key_pem(key)
    except SigningKeyError as exc:
        raise AuthBootError(
            f"agent authorization server: {exc}. Dev: mint it with manage.py mint_dev_oidc_signing_key and install it as the core_dev_agent profile's note says; "
            "a deployment provisions it (provision-secrets)."
        ) from None
    echo(f"  [auth] agent authorization server: signing key auth:{key} loads")
    return resolved


def check_idp_jwt(section: dict[str, Any], *, echo: Echo) -> None:
    """Refuse ``auth.idp_jwt`` issuers that cannot be trusted as declared (req-tap-auth-idp-jwt).

    The schema already requires every field. This adds what a schema cannot say: ids and issuers are
    unique, an id is not also an ``auth.providers`` id (both key ``ExternalIdentity`` rows), and every
    scope is a capability some registered tool declares, read or write (the scope vocabulary,
    ``tap_auth.idp_adapter.tool_scopes``; req-tap-auth-idp-jwt-12). An issuer may be given a write tool's
    capability; a capability no registered tool declares is refused. That bounds the vocabulary, not the
    reach: a scope is a capability, so it applies on every route that accepts this credential, not only to
    the tool that declares it. There is no consent screen on this path: the scopes written here apply to every
    user linked to the issuer, capped by that user's own capabilities and ``ai.delegate``.
    """
    from tap_auth.idp_adapter import tool_scopes

    entries = section.get("idp_jwt") or []
    if not entries:
        return
    provider_ids = {p.get("id") for p in section.get("providers") or [] if isinstance(p, dict)}
    vocabulary = set(tool_scopes())
    seen_ids: set[str] = set()
    seen_issuers: set[str] = set()
    for entry in entries:
        ident, issuer = entry["id"], entry["issuer"]
        if ident in seen_ids or ident in provider_ids:
            raise AuthBootError(f"auth.idp_jwt: issuer id {ident!r} is used twice (ids are shared with auth.providers)")
        if issuer in seen_issuers:
            raise AuthBootError(f"auth.idp_jwt: issuer {issuer!r} is declared twice")
        seen_ids.add(ident)
        seen_issuers.add(issuer)
        outside = sorted(set(entry["scopes"]) - vocabulary)
        if outside:
            raise AuthBootError(
                f"auth.idp_jwt {ident!r}: scopes {outside} are not capabilities a registered agent tool "
                f"declares; allowed: {sorted(vocabulary)}"
            )
        echo(f"  [auth] idp_jwt issuer {ident}: trusted for {entry['audience']!r}, scopes {sorted(entry['scopes'])}")


def apply_auth_boot_section(section: dict[str, Any], *, deploy: bool, echo: Echo) -> None:
    """Validate and apply the auth boot section (req-tap-auth-boot).

    ``deploy`` (True when not DEBUG) selects the strict posture: live provider
    self-tests + the Django deploy-security gate are enforced and FAIL aborts
    boot; a dev boot relaxes both but logs loudly. Always enforces the
    last-admin invariant.
    """
    from tap_auth.providers import ProviderConfig, get_provider

    validate_auth_section(section)
    _validate_initial_grants(section)
    _validate_group_roles(section)
    check_agent_oauth(section, echo=echo)
    check_idp_jwt(section, echo=echo)
    check_lockdown(section)

    providers = section.get("providers") or []
    for raw in providers:
        config = ProviderConfig.from_dict(raw)
        provider = get_provider(config.type)  # unknown type → UnknownProviderType (fails boot)
        # Malformed static config fails boot whatever critical_for_boot says: that flag covers live availability
        # only (req-tap-auth-providers-6; owner ruling Q237a, AI review PR# 2017 - tap).
        malformed = [r.check for r in provider.validate_config(config) if not r.ok]
        if malformed:
            raise AuthBootError(
                f"provider '{config.id}' config is malformed: {malformed}; this fails boot even when the provider "
                "is not critical_for_boot."
            )
        try:
            secrets = provider.resolve_secrets(config)
        except Exception as exc:  # noqa: BLE001 - resolution failure is a boot-fatal config error
            from tap.secret_masker import mask

            if config.critical_for_boot:
                raise AuthBootError(f"provider '{config.id}': secret resolution failed: {mask(str(exc))}") from None
            logger.warning(  # nosemgrep — a provider id and masked exception text; no secret value reaches here
                "[7c4a] non-critical provider %s: secret resolution failed: %s", config.id, mask(str(exc))
            )
            secrets = {}
        results = provider.self_test(config, secrets, live=deploy)
        fails = [r for r in results if not r.ok]
        for r in results:
            echo(f"  [auth] provider {config.id}: {r.status.value.upper():4} {r.phase.value:<7} {r.check}: {r.message}")
        if fails and config.critical_for_boot:
            raise AuthBootError(
                f"provider '{config.id}' self-test FAILED: {[r.check for r in fails]}; "
                "critical_for_boot — aborting boot."
            )
        if fails:
            logger.warning("[3b6d] non-critical provider %s self-test FAILED: %s", config.id, [r.check for r in fails])

    # Only providers that serve keep grants, link anyone or count as an admin's way in: under
    # auth.only_provider an excluded provider has no routes, so its IdP-group grants are swept like a removed
    # provider's, its links would grant roles nobody can sign in to use, and counting it would pass the
    # last-admin check with no admin path (AI review, PR# 2015 - tap).
    serving = serving_section(section)
    _sweep_stale_idp_grants(serving, echo=echo)
    skipped = apply_saml_links(serving, echo=echo)

    _enforce_last_admin_invariant(
        allow_lockout=bool(section.get("allow_admin_lockout", False)),
        declared_admin_path=_declares_admin_path(serving, skipped_links=skipped),
        echo=echo,
    )
    echo("Auth phase: auth section applied (providers validated, last-admin invariant enforced).")


def _sweep_stale_idp_grants(section: dict[str, Any], *, echo: Echo) -> None:
    """Drop IdP-granted roles no login can refresh any more (req-tap-auth-idp-groups).

    A login refreshes only its own provider's grants, so a provider removed from the record
    (no callback reaches TAP for it), or a role no longer anywhere in a provider's
    ``group_roles``, would otherwise leave its provenance pinning the role for good. Every
    boot sweeps those rows under the same rule as a login: a role configuration declares
    for the user stays, a role another provider's row still records stays, and anything
    else is removed. Runs before the last-admin invariant, which then judges the result.
    """
    from tap_auth.idp_grants import KEPT_DECLARED, REVOKED, drop_grant, user_grants_locked
    from tap_auth.models import IdpGroupGrant

    mappable: dict[str, set[str]] = {}
    for provider in section.get("providers") or []:
        if not isinstance(provider, dict) or not provider.get("id"):
            continue
        mapping = provider.get("group_roles")
        roles = mappable.setdefault(str(provider["id"]), set())
        if isinstance(mapping, dict):
            for granted in mapping.values():
                if isinstance(granted, list):
                    roles.update(str(r) for r in granted)

    declared: dict[str, set[str]] = {}
    for email in section.get("initial_admins") or []:
        declared.setdefault(str(email).lower(), set()).add(_ADMIN_ROLE)
    grants = section.get("initial_grants")
    if isinstance(grants, dict):
        for email, roles_for in grants.items():
            if isinstance(roles_for, list):
                declared.setdefault(str(email).lower(), set()).update(str(r) for r in roles_for)

    stale = [
        g
        for g in IdpGroupGrant.objects.select_related("user", "group").order_by("pk")
        if g.group.name not in mappable.get(g.provider_id, set())
    ]
    for grant in stale:
        user, role, provider_id = grant.user, grant.group.name, grant.provider_id
        with user_grants_locked(user):
            outcome = drop_grant(grant, declared=declared.get((user.email or "").lower(), set()))
        if outcome == REVOKED:
            logger.warning(
                "[c335] idp group role revoked at boot: provider=%s user=%s role=%s (provider or mapping gone)",
                provider_id,
                user.pk,
                role,
            )
            echo(f"  [auth] revoked {role} from user {user.pk}: provider {provider_id} no longer maps it")
        elif outcome == KEPT_DECLARED:
            echo(f"  [auth] kept {role} for user {user.pk}: provider {provider_id} gone, role declared by config")


def _declares_admin_path(section: dict[str, Any], *, skipped_links: frozenset[tuple[str, str]] = frozenset()) -> bool:
    """Whether the section declares a path to a human ``tap_admin`` on first login —
    a non-empty ``initial_admins``, any ``initial_grants`` entry granting ``tap_admin``, or
    a provider that auto-provisions and whose IdP ``group_roles`` maps a group to ``tap_admin``
    (req-tap-auth-idp-groups). Any one satisfies the last-admin invariant (req-tap-auth-boot).

    ``skipped_links`` are the (provider id, subject) record links boot declined to apply because the subject was
    unlinked (Q234b): they are no way in, so they never count (AI review, PR# 2017 - tap)."""
    # Email grants are applied on an email-verified sign-in; a saml sign-in never applies them. With every serving
    # provider saml and passwords and passkeys both off, nothing can apply them, so they are no admin path there
    # (AI review, PR# 2017 - tap): counting them would pass this check on an instance nobody can administer.
    providers = [p for p in section.get("providers") or [] if isinstance(p, dict)]
    saml_only = (
        bool(providers)
        and all(p.get("type") == "saml" for p in providers)
        and section.get("local_password_enabled") is False
        and section.get("passkeys_enabled") is False
    )
    if not saml_only:
        if section.get("initial_admins"):
            return True
        grants = section.get("initial_grants")
        if isinstance(grants, dict) and any(isinstance(r, list) and _ADMIN_ROLE in r for r in grants.values()):
            return True
    for provider in section.get("providers") or []:
        # A saml provider's record links are the record's own act: one granting tap_admin is a declared admin
        # (req-tap-auth-saml-identity-2, S2), so a record with only a SAML operator passes without initial_admins.
        if isinstance(provider, dict) and provider.get("type") == "saml":
            pid, links = str(provider.get("id")), provider.get("links") or []
            if any(
                isinstance(link, dict)
                and _ADMIN_ROLE in (link.get("roles") or [])
                and (pid, str(link.get("subject"))) not in skipped_links
                for link in links
            ):
                return True
        # Only a provider that can CREATE the user on first login is a bootstrap path: with
        # auto_provision false it can promote an existing linked user, never the first admin.
        if not isinstance(provider, dict) or provider.get("auto_provision", True) is False:
            continue
        mapping = provider.get("group_roles")
        if isinstance(mapping, dict) and any(isinstance(r, list) and _ADMIN_ROLE in r for r in mapping.values()):
            return True
    return False


def apply_saml_links(section: dict[str, Any], *, echo: Echo) -> frozenset[tuple[str, str]]:
    """Apply each ``saml`` provider's record ``links`` (req-tap-auth-saml-identity, S2) and warn of stale links.

    Each link names a subject, the person's email, the human-assignable roles to grant and why. The record is
    the authority: the link is written bound to the provider's current IdP entity ID and subject attribute, to
    the existing user with that email or to a new one, and the roles are granted. A subject already linked to a
    different user fails boot. Every link written is logged as the record's act.

    Links of the provider made under another entity ID or subject attribute no longer match any login
    (req-tap-auth-saml-identity-6); boot counts them per provider in a warning, and the operator unlinks them.

    Returns the (provider id, subject) links skipped because the subject was unlinked (Q234b), so the last-admin
    check never counts them.
    """
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group
    from django.db import transaction

    from tap_auth.models import ExternalIdentity, ExternalIdentityStatus, UserKind
    from tap_auth.roles import HUMAN_ASSIGNABLE_ROLES

    user_model = get_user_model()
    skipped: set[tuple[str, str]] = set()
    for provider in section.get("providers") or []:
        if not isinstance(provider, dict) or provider.get("type") != "saml":
            continue
        pid = str(provider["id"])
        entity, attribute = str(provider["idp_entity_id"]), str(provider["subject_attribute"])
        stale = (
            ExternalIdentity.objects.filter(provider_id=pid, provider_type="saml", status=ExternalIdentityStatus.ACTIVE)
            .exclude(idp_entity_id=entity, subject_attribute=attribute)
            .count()
        )
        if stale:
            logger.warning(
                "[7c45] saml provider %s: %d link(s) were made under another IdP entity ID or subject attribute and "
                "no longer match any login; unlink and relink them",
                pid,
                stale,
            )
            echo(f"  [auth] WARN saml provider {pid}: {stale} stale link(s) (another IdP entity ID or subject attribute)")
        for link in provider.get("links") or []:
            subject, email = str(link["subject"]), str(link["email"]).strip().lower()
            roles = list(link["roles"])
            bad = sorted(r for r in roles if r not in HUMAN_ASSIGNABLE_ROLES)
            if bad:
                raise AuthBootError(f"saml provider {pid!r}: a link grants non-human-grantable or unknown role(s) {bad}")
            with transaction.atomic():
                existing = (
                    ExternalIdentity.objects.select_for_update().filter(provider_id=pid, subject=subject).first()
                )
                if existing is not None and existing.provider_type != "saml":
                    # A row left by another provider type under a reused id is not this provider's link: changing it
                    # would grant roles the SAML login path never finds (AI review, PR# 2016 - tap), as link_identity
                    # refuses too.
                    raise AuthBootError(
                        f"saml provider {pid!r}: a record link's subject already has a {existing.provider_type!r} "
                        "identity under this provider id; unlink it first"
                    )
                if existing is not None and existing.status != ExternalIdentityStatus.ACTIVE:
                    # Boot never undoes an operator's unlink (owner ruling Q234b): the record's link is skipped, its
                    # roles are not granted, and only link_external_identity relinks the subject. Said loudly.
                    logger.warning(
                        "[996e] saml provider %s: the record names a subject that was unlinked; boot does not relink "
                        "it (relink with link_external_identity)",
                        pid,
                    )
                    echo(
                        f"  [auth] WARN saml provider {pid}: the record names an unlinked subject; not relinked "
                        "(relink with link_external_identity)"
                    )
                    skipped.add((pid, subject))
                    continue
                matches = list(user_model.objects.filter(email__iexact=email).order_by("pk")[:2])
                if len(matches) > 1:
                    # Never pick one of several (AI review, PR# 2016 - tap): the record names a person, not a row.
                    raise AuthBootError(f"saml provider {pid!r}: a link's email is not unique in TAP; fix the users")
                user = matches[0] if matches else None
                if user is not None and not user.is_active:
                    # An inactive user cannot sign in (saml-session-3), so it is no admin path and no grantee.
                    raise AuthBootError(f"saml provider {pid!r}: a link names an inactive TAP user; reactivate or fix")
                if existing is not None and (user is None or existing.user_id != user.pk):
                    # With no user by that email, keeping the linked user would grant the record's roles to
                    # someone the record does not name; creating one would leave the subject linked elsewhere.
                    raise AuthBootError(
                        f"saml provider {pid!r}: the record links a subject that is already linked to a different user"
                    )
                if existing is not None and (existing.idp_entity_id, existing.subject_attribute) != (entity, attribute):
                    # A link under another IdP or attribute is not replaced (req-tap-auth-saml-identity-6): the
                    # operator unlinks it, then relinks with link_external_identity (boot never relinks, Q234b).
                    raise AuthBootError(
                        f"saml provider {pid!r}: a record link's subject is linked under another IdP entity ID or "
                        "subject attribute; unlink it, then relink with link_external_identity"
                    )
                if user is None:
                    user = user_model.objects.create_user(username=email, email=email, user_kind=UserKind.HUMAN)
                    user.set_unusable_password()
                    user.save(update_fields=["password"])
                if existing is None:
                    ExternalIdentity.objects.create(
                        provider_id=pid,
                        provider_type="saml",
                        subject=subject,
                        user=user,
                        email_snapshot=email,
                        idp_entity_id=entity,
                        subject_attribute=attribute,
                    )
                else:
                    # Only an active link reaches here, already bound to this user, entity and attribute.
                    existing.save(update_fields=["last_seen"])
                for role in roles:
                    user.groups.add(Group.objects.get(name=role))
            logger.info(
                "[7c46] saml provider %s: the record links a subject to user %s with roles %s (reason: %s)",
                pid,
                user.pk,
                roles,
                link["reason"],
            )
            echo(f"  [auth] saml provider {pid}: record link -> user {user.pk} roles {roles}")
    return frozenset(skipped)


def _validate_initial_grants(section: dict[str, Any]) -> None:
    """Boot-fatal guard: every role named in ``initial_grants`` must be a defined,
    HUMAN-assignable role (req-tap-auth-roles).

    The schema enum already constrains the role values; this is defense-in-depth
    against schema/registry drift (an enum that outlives a role rename, or a role
    whose ``assignable_to`` dropped ``human``) and gives a precise boot failure
    rather than a silent grant the adapter would later refuse. Importing the role
    registry is safe here — boot phase, not settings-import time."""
    grants = section.get("initial_grants")
    if not isinstance(grants, dict):
        return
    from tap_auth.roles import HUMAN_ASSIGNABLE_ROLES

    offending: set[str] = set()
    for role_list in grants.values():
        if isinstance(role_list, list):
            offending.update(r for r in role_list if r not in HUMAN_ASSIGNABLE_ROLES)
    if offending:
        raise AuthBootError(
            f"auth.initial_grants names non-human-grantable or unknown role(s): {sorted(offending)}. "
            f"Only human-assignable roles may be granted at login: {sorted(HUMAN_ASSIGNABLE_ROLES)}."
        )


def _validate_group_roles(section: dict[str, Any]) -> None:
    """Boot-fatal guard for IdP group mapping (req-tap-auth-idp-groups): every role a
    provider's ``group_roles`` names must be human-assignable, and a provider that declares
    ``required_groups`` or ``group_roles`` must name its ``groups_claim``. The schema already
    says both; this is the same defense-in-depth ``_validate_initial_grants`` gives, with a
    precise boot failure instead of a grant the adapter would refuse at login."""
    from tap_auth.roles import HUMAN_ASSIGNABLE_ROLES

    for provider in section.get("providers") or []:
        if not isinstance(provider, dict):
            continue
        pid = provider.get("id", "<unnamed>")
        mapping = provider.get("group_roles")
        if (mapping or provider.get("required_groups")) and not str(provider.get("groups_claim") or "").strip():
            raise AuthBootError(
                f"provider '{pid}' declares required_groups or group_roles but no groups_claim: "
                "name the token claim that carries group membership (Okta: 'groups')."
            )
        if not isinstance(mapping, dict):
            continue
        offending = {r for role_list in mapping.values() if isinstance(role_list, list) for r in role_list}
        offending -= HUMAN_ASSIGNABLE_ROLES
        if offending:
            raise AuthBootError(
                f"provider '{pid}' group_roles names non-human-grantable or unknown role(s): {sorted(offending)}. "
                f"Only human-assignable roles may be granted at login: {sorted(HUMAN_ASSIGNABLE_ROLES)}."
            )


def _pending_admin_invitation_exists() -> bool:
    """Whether a live (pending, unexpired) first-enrollment invitation grants
    ``tap_admin`` — the genesis ``enroll_admin`` path to a human admin on first login
    (req-tap-auth-passkey-genesis-3). Uses the JSONB ``grants`` containment operator."""
    from django.utils import timezone

    from tap_auth.models import Invitation, InvitationAction, InvitationStatus

    return Invitation.objects.filter(
        status=InvitationStatus.PENDING,
        action=InvitationAction.ENROLL_FIRST,
        expires_at__gt=timezone.now(),
        grants__contains=[_ADMIN_ROLE],
    ).exists()


def _enforce_last_admin_invariant(*, allow_lockout: bool, declared_admin_path: bool, echo: Echo) -> None:
    """Boot must not converge to zero active human tap_admin (req-tap-auth-boot).

    Satisfied when ANY of: an active human admin already exists; the profile
    declares ``initial_admins`` (a path to admin on first login — not a lockout);
    or ``allow_admin_lockout`` break-glass is set. Otherwise a hard boot failure
    (recovery via the out-of-band management/shell floor).
    """
    from django.contrib.auth import get_user_model

    from tap_auth.models import UserKind

    user_model = get_user_model()
    active_human_admins = user_model.objects.filter(
        is_active=True,
        deactivated_at__isnull=True,
        user_kind=UserKind.HUMAN,
        groups__name=_ADMIN_ROLE,
    ).count()

    if active_human_admins > 0:
        echo(f"Auth phase: last-admin invariant OK ({active_human_admins} active human admin(s)).")
        return
    if declared_admin_path:
        echo("Auth phase: last-admin invariant OK (initial_admins declared — admin on first login).")
        return
    if _pending_admin_invitation_exists():
        # A genesis `enroll_admin` invitation is an unredeemed path to admin — exactly
        # like initial_admins, but via the passkey enrollment chokepoint. Boot should
        # not lock out just because the operator has minted but not yet redeemed it
        # (req-tap-auth-passkey-genesis-3).
        echo("Auth phase: last-admin invariant OK (pending tap_admin enrollment invitation).")
        return
    if allow_lockout:
        logger.warning("[5e22] admin lockout permitted by break-glass: zero active human tap_admin")
        echo("Auth phase: WARNING — zero active human admin, permitted by allow_admin_lockout.")
        return
    raise AuthBootError(
        "applying this profile would leave NO active human tap_admin, and neither initial_admins "
        "nor allow_admin_lockout is set. Declare an initial admin (auth.initial_admins + a login) "
        "or set allow_admin_lockout for a deliberate headless standup. Aborting."
    )
