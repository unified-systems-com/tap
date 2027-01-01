"""Boot-profile loading, schema validation, and parsing.

TAP-IMPLEMENTS: req-boot-profile@16f73031a630/1ffd6ca3fc49 (derivation) — profile resolution,
    schema validation and parsing into the runtime model happen here.

TAP-IMPLEMENTS: req-boot-required-secrets@17659fc980df/1ffd6ca3fc49 (derivation) — the
    declared-secret-requirements model and its Rule A resolution live here.

The bootloader owns profile handling (req-boot-app): this module resolves a
profile id to its `boot/<id>.boot.json` file, validates it against the boot-profile
JSON Schema (shape only — semantic pre-resolution of plugin/collector keys
happens in the population phase, req-boot-population-4), and parses it into a
typed `BootProfile`. The richer app-owned multi-section composition is deferred
(req-boot-sections); v0 reads the single `population` section directly.

Spec: specs/spec-tap-boot-v0.md (req-boot-profile).
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from django.conf import settings

from tap import installation_identity
from tap.boot_naming import profile_not_found_message, profile_path, step_enabled
from tap.jsonfiles import JsonFileError, discover_json_files, instance_id, load_json_file

# Declared public surface. tap_boot.profile is the boot-profile *contract* (the
# schema types + loaders) that the boot commands and orchestrator consume — a small,
# legitimately-public API. Declared explicitly and frozen by the Family-B public-surface
# ceiling ratchet (tap/guards/public_surface.py); `_parse` and friends stay sealed.
__all__ = [
    "BootProfileError",
    "SeedPluginStep",
    "FireCollectorStep",
    "RequiredSecret",
    "ProfileConfiguration",
    "BootProfile",
    "PopulationStep",
    "DEFAULT_ON_FAILURE",
    "boot_dir",
    "profile_ids",
    "profile_install_slugs",
    "installable_profile_ids",
    "load_profile",
]

_SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "boot.schema.json"

logger = logging.getLogger(__name__)

# The secrets section's value stores (req-tap-aws-secrets). `disk`: inline data under
# TAP_SECRETS_ROOT. `aws_secrets_manager`: a generated pointer envelope; the value is fetched
# into memory through the `aws-secrets-source` provider, whose registered name this is.
VALUE_STORE_DISK = "disk"
VALUE_STORE_AWS = "aws_secrets_manager"
VALUE_STORE_MINT = "mint"

# The scopes of the two consumers outside population (req-tap-aws-secrets): an auth
# provider's client credentials (tap_auth.providers.secrets, scope "auth") and a private
# plugin repository's install credential (tap.plugin_source_auth.SOURCE_SECRET_SCOPE).
AUTH_CONSUMER_SCOPE = "auth"
# The record key of the section, used in messages (req-tap-aws-secrets).
SECTION_NAME = "secrets"
INSTALL_CONSUMER_SCOPE = "tap_plugins.source"

# Profile-level default when the population section omits `on_failure`. Abort is
# the safe default: a half-populated standup should fail loud, not look healthy.
DEFAULT_ON_FAILURE = "abort"


class BootProfileError(Exception):
    """Raised when a profile cannot be found, read, or validated."""


@dataclass(frozen=True)
class SeedPluginStep:
    """A `seed-plugin` population step (req-boot-population-2)."""

    plugin: str
    enabled: bool
    bundle: str | None = None
    note: str = ""

    type: str = "seed-plugin"


@dataclass(frozen=True)
class RequiredSecret:
    """One declared secret requirement (req-boot-required-secrets-1).

    Exactly the envelope identity — scope/key/kind — plus the least-privilege
    `note`. References only, never values (req-boot-secrets).
    """

    scope: str
    key: str
    kind: str
    note: str
    # Where the value lives (req-tap-aws-secrets): "disk" or "aws_secrets_manager". A legacy
    # `required_secrets` entry without it reads as "disk" (with a warning, for one release).
    source: str = VALUE_STORE_DISK
    # aws_secrets_manager only: the Secrets Manager secret NAME, never an ARN.
    secret_id: str | None = None

    @property
    def ref(self) -> str:
        """The bare ``scope:key`` form population steps reference this entry by."""
        return f"{self.scope}:{self.key}"


@dataclass(frozen=True)
class FireCollectorStep:
    """A `fire-collector` population step (req-boot-population-2)."""

    key: str
    enabled: bool
    run_mode: str = "full"
    # Seconds to await this collector's job to a terminal state. None ⇒ the
    # bootloader's default (DEFAULT_COLLECTOR_TIMEOUT_SECONDS). Slow collectors
    # (a full cloud pull) declare a higher value here.
    timeout_seconds: int | None = None
    note: str = ""
    # Bare "scope:key" references into the profile's required_secrets manifest
    # (req-boot-required-secrets-2). Strings, not objects, by design.
    secrets: tuple[str, ...] = ()  # TAP-SECRET-FLOW: scope:key references, never values
    # The run configuration to fire, by entity_id; required when the collector has more than one
    # (req-tap-cares-runconfig-selection-2). None: the collector's only configuration.
    configuration: str | None = None

    type: str = "fire-collector"


@dataclass(frozen=True)
class ProfileConfiguration:
    """One entry of the profile's `configurations` section (req-tap-cares-runconfig-boot).

    A run configuration of a configurable collector, emitter, action or receiver, applied by `entity_id`
    at every boot. `component_type` is "collector", "emitter", "action" or "receiver", `component` its
    registry key, or a receiver's route app label. An entry never switches a route on: that is an
    operator act (`api_route on`).
    """

    entity_id: str
    component_type: str
    component: str
    name: str
    settings: dict[str, Any]
    enabled: bool
    description: str = ""
    secret: str = ""  # TAP-SECRET-FLOW: a scope:key reference, never a value
    note: str = ""
    # A collector entry states both; any other entry states neither (req-tap-cares-runconfig-reconcile).
    reconcile_authority: bool | None = None
    reconcile_budget: int | None = None
    # Optional on a collector, action or receiver entry: dimension name or id to a fixed value, set on
    # everything the configuration's runs write. None stamps nothing (req-tap-cares-runconfig-stamp-dimensions).
    stamp_dimensions: dict[str, str] | None = None

    @property
    def label(self) -> str:
        return f"configuration:{self.entity_id} ({self.component_type} {self.component})"


PopulationStep = SeedPluginStep | FireCollectorStep


@dataclass(frozen=True)
class BootProfile:
    profile_id: str
    version: int
    description: str
    on_failure: str
    steps: tuple[PopulationStep, ...]
    # False when the record's population section does not say, and `on_failure` holds the loader's
    # default. The boot resolves the effective value by the ladder and records which it was.
    on_failure_declared: bool = True
    # Raw `population.collector_preflight` value, when the profile declares one.
    # None = not declared; the orchestrator resolves the effective value via the
    # boot-variable ladder (env > profile > default true, req-boot-obs-preflight-4).
    collector_preflight: bool | None = None
    # Raw auth section (req-tap-auth-boot). tap_auth owns its schema fragment and
    # validates it strictly in the boot auth phase; the bootloader only carries it.
    auth: dict[str, Any] | None = None
    # Raw web section (req-boot-web-section): the operator's landing decision. tap_web
    # owns the reading (tap_web/boot.py) and the verification; the bootloader carries it.
    web: dict[str, Any] | None = None
    # Raw ai section (req-boot-ai-section): the agent tool bounds. tap_ai owns the reading
    # (tap_ai/boot.py); the bootloader carries it and records the resolved bounds.
    ai: dict[str, Any] | None = None
    # Raw api section (req-boot-api-routes): the mounts that serve non-session credentials. tap_api
    # owns the reading (tap_api/boot.py); the bootloader carries it and applies it after population.
    api: dict[str, Any] | None = None
    # The canonical sha256 of the record file this profile was loaded from (tap.boot_records), so an
    # act the record makes in an operator's place can name it (req-boot-record-operator-2). None only
    # for a profile built in code rather than loaded.
    digest: str | None = None
    # Deployment-context classification, orthogonal to the plugin set. None = unclassified.
    # Fail-closed guards (e.g. the dev-passkey import gate, req-tap-auth-passkey-dev-bootstrap-4)
    # allowlist off an EXPLICIT value; it only tightens, never the DEBUG posture selector.
    profile_kind: str | None = None
    # Declared secret requirements (req-boot-required-secrets). Kept coherent with
    # the steps' `secrets` refs by _validate_secret_coherence at load.
    required_secrets: tuple[RequiredSecret, ...] = ()  # TAP-SECRET-FLOW: declarations, never values
    # The `configurations` section (req-tap-cares-runconfig-boot).
    configurations: tuple[ProfileConfiguration, ...] = ()
    # The installation's declared identity (req-tap-bake-identity-declared, tap#1731). Required by
    # the schema; None only for a profile built in code rather than loaded.
    identity: installation_identity.IdentityDeclaration | None = None

    @property
    def enabled_configurations(self) -> tuple[ProfileConfiguration, ...]:
        return tuple(c for c in self.configurations if c.enabled)

    @property
    def has_population(self) -> bool:
        # Configurations apply inside the population phase (req-tap-cares-runconfig-boot), so a
        # profile carrying only configurations still has one.
        return bool(self.steps or self.configurations)

    @property
    def has_auth(self) -> bool:
        return bool(self.auth)

    @property
    def enabled_steps(self) -> tuple[PopulationStep, ...]:
        return tuple(s for s in self.steps if s.enabled)


def boot_dir() -> Path:
    """Top-level ``boot/`` directory holding profile data files."""
    return Path(settings.BASE_DIR) / "boot"


def profile_ids() -> list[str]:
    return [instance_id(p, role="boot") for p in discover_json_files(boot_dir(), role="boot")]


def profile_install_slugs(profile_id: str) -> frozenset[str]:
    """The enabled ``install.plugins[].slug`` set a profile brings into the stack.

    Read from ``boot/<id>.boot.json`` schema-validated (the parsed ``BootProfile``
    models *population* steps, not *install* steps; validating here too closes the
    raw-read divergence a spawn-supplied unvalidated profile could hit). This is the atom of install-awareness:
    a profile only resolves/boots in a stack that already has all these plugins.
    """
    raw = load_json_file(profile_path(boot_dir(), profile_id), schema=_SCHEMA_PATH)
    plugins = raw.get("install", {}).get("plugins", [])
    return frozenset(p["slug"] for p in plugins if step_enabled(p))


def installable_profile_ids(installed: Collection[str]) -> list[str]:
    """Shipped profile ids whose install plugins are all present in ``installed``.

    The single install-awareness point shared by every promote surface that resolves
    profiles: the pytest ``ProfileResolutionGuard`` and the cold-boot gate's
    ``profiles:resolve`` step. A focused session holds a plugin subset (``core_dev`` =
    just ``grid_fixtures``), so a profile that installs an absent plugin is not
    installable here; the stack that installs it resolves it. Keeping the filter in
    one place stops the surfaces from drifting apart.
    """
    have = set(installed)
    return [pid for pid in profile_ids() if profile_install_slugs(pid) <= have]


def load_profile(profile_id: str) -> BootProfile:
    """Load, schema-validate, and parse ``boot/<profile_id>.boot.json``.

    Raises `BootProfileError` (loud, machine-readable) on a missing file, unreadable
    JSON, or schema-validation failure — never returns a malformed profile.
    """
    path = profile_path(boot_dir(), profile_id)
    if not path.is_file():
        raise BootProfileError(profile_not_found_message(boot_dir(), profile_id))

    try:
        data = load_json_file(path, schema=_SCHEMA_PATH)
    except JsonFileError as exc:
        raise BootProfileError(f"Boot profile '{profile_id}': {exc}") from exc

    from tap.boot_records import canonical_digest_data

    # The digest of the parsed record itself, never of a second read of the file: an act stored
    # with it names exactly the contents this boot applies.
    return dataclasses.replace(_parse(profile_id, data), digest=canonical_digest_data(data))


_COMPONENT_KEYS = ("collector", "emitter", "action", "receiver")


def _component_key(profile_id: str, entry: dict[str, Any]) -> str:
    """Which of `collector`, `emitter`, `action` or `receiver` a configurations entry names its component with.

    The schema requires exactly one (req-tap-cares-runconfig-boot, req-tap-cares-runconfig-action); an
    entry that reaches here with none or several is refused, never read as one of the kinds.
    """
    named = [key for key in _COMPONENT_KEYS if key in entry]
    if len(named) != 1:
        raise BootProfileError(
            f"Boot profile '{profile_id}': configurations entry {entry.get('entity_id')!r} names its component "
            f"with {', '.join(named) or 'none'} of collector, emitter, action, receiver; it names exactly one "
            "(req-tap-cares-runconfig-boot)."
        )
    return named[0]


_RECONCILE_FIELDS = ("reconcile_authority", "reconcile_budget")
# The component kinds whose runs write grid data through GRIFT, so whose configuration may stamp.
_STAMPING_KINDS = ("collector", "action", "receiver")


def _stamp_dimensions(profile_id: str, entry: dict[str, Any]) -> dict[str, str] | None:
    """A configurations entry's `stamp_dimensions`, or the refusal of what can be judged offline.

    The field is optional on every entry, and leaving it out or giving `{}` stamps nothing
    (req-tap-cares-runconfig-stamp-dimensions-1). Refused here, at load, before any boot write: a
    non-empty stamp on an entry of a kind that writes no GRIFT (-9), and a member that names a
    `tap.*` key, which only the grid writes. The schema has already held every value to a
    non-empty string. Whether each member resolves to a live dimension is a fact of the grid, so it
    is judged when the entry is applied, by the check every configuration write passes.
    """
    stamp = entry.get("stamp_dimensions")
    if not stamp:
        return None
    kind = _component_key(profile_id, entry)
    where = f"Boot profile '{profile_id}': configurations entry {entry.get('entity_id')!r} ({kind} {entry[kind]})"
    if kind not in _STAMPING_KINDS:
        article = "an" if kind[0] in "aeiou" else "a"
        raise BootProfileError(
            f"{where}: stamp_dimensions is not valid on {article} {kind} configuration. Its runs write no GRIFT "
            "document, so the stamp would never be applied; remove the field "
            "(req-tap-cares-runconfig-stamp-dimensions-9)."
        )
    reserved = sorted(name for name in stamp if name.startswith("tap."))
    if reserved:
        raise BootProfileError(
            f"{where}: stamp_dimensions names {', '.join(reserved)}. A tap.* dimension is written by the grid "
            "only; remove the member(s) (req-tap-cares-runconfig-stamp-dimensions-1)."
        )
    return dict(stamp)


def _reconcile_fields(profile_id: str, entry: dict[str, Any]) -> dict[str, Any]:
    """A configurations entry's `reconcile_authority` and `reconcile_budget`, or the refusal.

    A collector entry states both, and nothing fills either in; an emitter, action or receiver entry
    states neither (req-tap-cares-runconfig-reconcile-2, -8). Refused here, at load, so no boot
    writes anything from a profile that gets it wrong. An entry that is not enabled is held to the
    same rule: it is the same statement, and it must not start failing on the day it is enabled.
    """
    kind = _component_key(profile_id, entry)
    stated = [name for name in _RECONCILE_FIELDS if name in entry]
    if kind == "collector":
        missing = [name for name in _RECONCILE_FIELDS if name not in entry]
        if missing:
            raise BootProfileError(
                f"Boot profile '{profile_id}': configurations entry {entry.get('entity_id')!r} (collector "
                f"{entry[kind]}) does not state {' or '.join(missing)}. A collector configuration states both "
                "reconcile_authority (true or false) and reconcile_budget (an integer of at least 0), and nothing "
                "fills either in (req-tap-cares-runconfig-reconcile-2)."
            )
        return {name: entry[name] for name in _RECONCILE_FIELDS}
    if stated:
        article = "an" if kind[0] in "aeiou" else "a"
        raise BootProfileError(
            f"Boot profile '{profile_id}': configurations entry {entry.get('entity_id')!r} ({kind} {entry[kind]}): "
            + "; ".join(f"{name} is not valid on {article} {kind} configuration" for name in stated)
            + ". Only a collector's run reconciles; remove the field(s) (req-tap-cares-runconfig-reconcile-8)."
        )
    return {}


def _parse(profile_id: str, data: dict[str, Any]) -> BootProfile:
    population = data.get("population") or {}
    steps: list[PopulationStep] = []
    for raw in population.get("steps", []):
        if raw["type"] == "seed-plugin":
            steps.append(
                SeedPluginStep(
                    plugin=raw["plugin"],
                    enabled=raw["enabled"],
                    bundle=raw.get("bundle"),
                    note=raw.get("note", ""),
                )
            )
        else:  # schema's oneOf guarantees the only other type is fire-collector
            steps.append(
                FireCollectorStep(
                    key=raw["key"],
                    enabled=raw["enabled"],
                    run_mode=raw.get("run_mode", "full"),
                    timeout_seconds=raw.get("timeout_seconds"),
                    note=raw.get("note", ""),
                    secrets=tuple(raw.get("secrets", [])),
                    configuration=raw.get("configuration"),
                )
            )

    try:
        identity = installation_identity.parse_declaration(data, profile_id)
    except installation_identity.IdentityError as exc:
        raise BootProfileError(f"Boot profile '{profile_id}': {exc}") from None
    profile = BootProfile(
        profile_id=profile_id,
        identity=identity,
        version=data["version"],
        description=data.get("description", ""),
        on_failure=population.get("on_failure", DEFAULT_ON_FAILURE),
        on_failure_declared="on_failure" in population,
        steps=tuple(steps),
        collector_preflight=population.get("collector_preflight"),
        auth=data.get("auth"),
        web=data.get("web"),
        ai=data.get("ai"),
        api=data.get("api"),
        profile_kind=data.get("profile_kind"),
        required_secrets=_minted_checked(profile_id, identity, _secret_entries(profile_id, data)),
        configurations=tuple(
            ProfileConfiguration(
                entity_id=e["entity_id"],
                component_type=_component_key(profile_id, e),
                component=e[_component_key(profile_id, e)],
                name=e["name"],
                settings=dict(e["settings"]),
                enabled=e["enabled"],
                description=e.get("description", ""),
                secret=e.get("secret", ""),
                note=e.get("note", ""),
                **_reconcile_fields(profile_id, e),
                stamp_dimensions=_stamp_dimensions(profile_id, e),
            )
            for e in data.get("configurations", [])
        ),
    )
    _refuse_unusable_signing_key_name(profile_id, data)
    consumers = list(_auth_and_install_consumers(data))
    if identity.secret_ref:
        # The secret key's pointer consumes its entry (rule B); parse_declaration already refused a
        # pointer that names no entry, or one of the wrong kind.
        consumers.append((identity.secret_ref, "identity.secret_key"))
    _validate_secret_coherence(profile, extra_consumers=tuple(consumers))
    return profile


def _minted_checked(
    profile_id: str, identity: installation_identity.IdentityDeclaration, entries: tuple[RequiredSecret, ...]
) -> tuple[RequiredSecret, ...]:
    """Refuse a ``source: mint`` entry the installation could not mint or keep (req-tap-bake-minted-secrets).

    Two refusals, both naming the entry: a kind with no generator, and a record whose identity is
    wholly ``environment``, since then no initializer runs and nothing would ever make the secret.
    """
    from tap.minted_secrets import MINTABLE_KINDS

    for entry in entries:
        if entry.source != VALUE_STORE_MINT:
            continue
        if entry.kind not in MINTABLE_KINDS:
            raise BootProfileError(
                f"Boot profile '{profile_id}': secret {entry.scope}:{entry.key} declares source 'mint', but kind "
                f"{entry.kind!r} has no generator; an installation can mint only: {', '.join(sorted(MINTABLE_KINDS))}"
            )
        if not identity.needs_initializer:
            raise BootProfileError(
                f"Boot profile '{profile_id}': secret {entry.scope}:{entry.key} declares source 'mint', but the "
                "record's identity is wholly 'environment', so no initializer runs and nothing would mint or keep it"
            )
    return entries


def _secret_entries(profile_id: str, data: dict[str, Any]) -> tuple[RequiredSecret, ...]:
    """The record's secrets section (req-tap-aws-secrets), read from ``secrets`` or, for one
    release, the deprecated ``required_secrets`` (the schema refuses both at once)."""
    if "required_secrets" in data:
        logger.warning(
            "[b5e1] boot record %r: 'required_secrets' is deprecated; rename it to 'secrets' and give "
            "each entry a 'source' (req-tap-aws-secrets). It stops being accepted next release.",
            profile_id,
        )
    raw = data.get("secrets", data.get("required_secrets", []))
    # Positions, not names: the warning carries nothing read from the entries themselves.
    unsourced = [str(i + 1) for i, e in enumerate(raw) if "source" not in e]
    if unsourced:
        logger.warning(
            "[b5e2] boot record %r: %s entr(y/ies) #%s declare no 'source'; read as 'disk' for one release "
            "(req-tap-aws-secrets). Declare it.",
            profile_id,
            SECTION_NAME,
            ", #".join(unsourced),
        )
    entries = []
    for e in raw:
        entries.append(
            RequiredSecret(
                scope=e["scope"],
                key=e["key"],
                kind=e["kind"],
                note=e["note"],
                source=e.get("source", VALUE_STORE_DISK),
                secret_id=e.get("secret_id"),
            )
        )
    return tuple(entries)


def _refuse_unusable_signing_key_name(profile_id: str, data: dict[str, Any]) -> None:
    """Refuse a signing key name that is not a name, or one set under its former name, before the secrets rules run.

    req-boot-variable-resolution-9 and -10.

    A refused name is no consumer, so with nothing else naming its entry the stale-entry rule would
    fail first and tell the operator to remove an entry, when the fix is the setting. The refusal
    names the setting and the layer that set it, never the value.
    """
    from tap_auth.boot import KEY_SIGNING_KEY, agent_oauth_from_section, retired_setting_problems

    auth = data.get("auth")
    section = auth if isinstance(auth, dict) else None
    resolved = agent_oauth_from_section(section)
    # A former name (req-boot-variable-resolution-10) is a refused name too: told here, the operator
    # renames the setting instead of being sent to a secrets entry that only looks stale.
    if KEY_SIGNING_KEY in resolved.unusable or retired_setting_problems(section):
        raise BootProfileError(
            f"Boot profile '{profile_id}': agent authorization server: " + "; ".join(resolved.problems)
        )


def _auth_and_install_consumers(data: dict[str, Any]) -> Iterator[tuple[str, str]]:
    """``(ref, consumer label)`` for the secret consumers outside population (req-tap-aws-secrets).

    - An auth provider that takes client credentials: scope ``auth``, key = its ``secret``
      override or its id. A GitHub device-flow entry has a public client and takes none, and a
      ``saml`` provider takes none at all: TAP sends unsigned AuthnRequests (S4) and trusts the IdP by
      its metadata, so the schema forbids ``secret`` on it (spec-tap-auth-saml-v0, The saml Provider Type).
    - The agent authorization server's signing key, when ``auth.agent_oauth`` is enabled: scope ``auth``.
    - An install source's ``credential``: scope ``tap_plugins.source``.
    """
    auth = data.get("auth") or {}
    for provider in auth.get("providers") or []:
        if not isinstance(provider, dict) or provider.get("device_flow") is True or provider.get("type") == "saml":
            continue
        key = provider.get("secret") or provider.get("id")
        if key:
            yield f"{AUTH_CONSUMER_SCOPE}:{key}", f"auth provider '{provider.get('id')}'"
    agent_oauth = auth.get("agent_oauth")
    declared_key = ""
    if isinstance(agent_oauth, dict) and agent_oauth.get("enabled") is True and agent_oauth.get("signing_key_ref"):
        # The agent authorization server's signing key (spec-tap-auth-agent-oauth-v0, owner ruling Q11a).
        # The record's own statement keeps its entry referenced even while the environment turns the
        # server off or names another key: the secrets section is checked against the record it sits in.
        declared_key = str(agent_oauth["signing_key_ref"])
        yield f"{AUTH_CONSUMER_SCOPE}:{declared_key}", "agent authorization server signing key"
    from tap_auth.boot import KEY_SIGNING_KEY, agent_oauth_from_section

    effective = agent_oauth_from_section(auth if isinstance(auth, dict) else None)
    effective_key = effective.values.get(KEY_SIGNING_KEY)
    named_by_environment = effective.source.get(KEY_SIGNING_KEY) == "env"
    uncounted = isinstance(effective_key, str) and bool(effective_key) and effective_key != declared_key
    # Three rules, and a name is counted once. Above: the record's name while the RECORD enables the
    # server. Here: (1) the name the ENVIRONMENT gives, with the server on or off, so turning the
    # server off by the environment never makes its entry stale; (2) the effective name while the
    # server is effectively ON, whichever layer gave it, because that is the key the server will load
    # (a record that leaves the server off and names a key, turned on by the environment alone). A
    # disabled record's name with the server off consumes nothing. Only a usable name reaches here.
    if uncounted and (named_by_environment or effective.enabled):
        label = "environment" if named_by_environment else "enabled by the environment"
        yield f"{AUTH_CONSUMER_SCOPE}:{effective_key}", f"agent authorization server signing key ({label})"
    for plugin in (data.get("install") or {}).get("plugins") or []:
        if not isinstance(plugin, dict) or not step_enabled(plugin):
            continue
        source = plugin.get("source") or {}
        credential = source.get("credential") if isinstance(source, dict) else None
        if credential:
            yield f"{INSTALL_CONSUMER_SCOPE}:{credential}", f"install source of '{plugin.get('slug')}'"


def _validate_secret_coherence(profile: BootProfile, *, extra_consumers: tuple[tuple[str, str], ...] = ()) -> None:
    """The two fail-loud rules keeping the dual declaration a checksum, not a drift point.

    Rule A (req-boot-required-secrets-3): every ENABLED step's secret ref resolves to a
    ``required_secrets`` entry. Enabled-scoped deliberately: rule B forces removing the
    entry when its last consuming step is disabled, so the disabled step's dangling ref
    must not itself invalidate the profile — re-enabling the step is what re-demands the
    entry (and fails loud until it is restored).

    Rule B (req-boot-required-secrets-4): every entry is referenced by ≥1 enabled step —
    a stale entry (nothing enabled consumes it) invalidates the profile, so disabling a
    step mechanically drops its requirement.

    ``extra_consumers`` are the auth providers and install sources (req-tap-aws-secrets).
    They count as references for rule B; for rule A, a missing entry warns for one release
    and then becomes an error like a step's.
    """
    declared = {entry.ref for entry in profile.required_secrets}
    if len(declared) != len(profile.required_secrets):
        dupes = sorted(
            {e.ref for e in profile.required_secrets if sum(x.ref == e.ref for x in profile.required_secrets) > 1}
        )
        raise BootProfileError(
            f"Boot profile '{profile.profile_id}': duplicate secrets entr(y/ies): {', '.join(dupes)}."
        )

    ids = [c.entity_id for c in profile.configurations]
    duplicated = sorted({i for i in ids if ids.count(i) > 1})
    if duplicated:
        raise BootProfileError(
            f"Boot profile '{profile.profile_id}': configurations entr(y/ies) share an entity_id: "
            f"{', '.join(duplicated)} (req-tap-cares-runconfig-boot)."
        )

    referenced: set[str] = set()
    for entry in profile.enabled_configurations:
        if entry.secret:
            referenced.add(entry.secret)
            if entry.secret not in declared:
                raise BootProfileError(
                    f"Boot profile '{profile.profile_id}': {entry.label} names secret '{entry.secret}' but "
                    "the secrets section declares no such entry (req-boot-required-secrets-3). "
                    "Add the entry (scope/key/kind + least-privilege note)."
                )
    for step in profile.enabled_steps:
        refs = getattr(step, "secrets", ())
        for ref in refs:
            referenced.add(ref)
            if ref not in declared:
                raise BootProfileError(
                    f"Boot profile '{profile.profile_id}': step '{_step_name(step)}' references secret "
                    f"'{ref}' but the secrets section declares no such entry (req-boot-required-secrets-3). "
                    "Add the entry (scope/key/kind + least-privilege note)."
                )

    undeclared = 0
    for ref, _label in extra_consumers:
        referenced.add(ref)
        if ref not in declared:
            undeclared += 1
    if undeclared:
        # A count, not the names: run the provision-secrets skill or read the auth and install
        # sections to see which consumer lacks an entry.
        logger.warning(
            "[b5e3] boot record %r: %d auth provider or install source consumer(s) have no entry in the %s "
            "section (req-tap-aws-secrets). Add the entries; this becomes an error next release.",
            profile.profile_id,
            undeclared,
            SECTION_NAME,
        )

    stale = sorted(declared - referenced)
    if stale:
        raise BootProfileError(
            f"Boot profile '{profile.profile_id}': secrets entr(y/ies) referenced by no enabled "
            f"step, configuration, auth provider, install source or identity.secret_key: {', '.join(stale)} (req-boot-required-secrets-4). Remove the stale entr(y/ies) — "
            "disabling a step drops its requirement."
        )


def _step_name(step: PopulationStep) -> str:
    if isinstance(step, FireCollectorStep):
        return f"fire-collector:{step.key}"
    return f"seed-plugin:{step.plugin}"
