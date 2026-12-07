"""Run-configuration declarations: what a collector or emitter class says about its settings.

req-tap-cares-runconfig-schema, req-tap-cares-runconfig-schema-migration,
req-tap-cares-runconfig-concurrency (tap_cares/specs/spec-tap-cares-run-configuration.md).

Every collector and emitter class declares, in its code, exactly one of:

    CONFIG_SCHEMA: ClassVar[dict]           # JSON Schema with "$id", top-level type "object"
    CONFIG_SCHEMA_VERSION: ClassVar[int]    # 1 or more
    CONFIG_MIGRATIONS: ClassVar[dict[int, Callable[[dict], dict]]]  # optional; keyed by the
                                            # version each step ARRIVES at (2..VERSION)

    RUN_CONFIGURATION = NOT_CONFIGURABLE    # tap_cares.NOT_CONFIGURABLE

and both overlap booleans:

    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool]
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool]

Nothing is inferred from silence (explicit over silent defaults). This module is pure
Python with no Django or grid import, so a plugin's unit tests can call the author
helpers (`assert_config_schema`, `assert_migrates`) without a database.

The migration-step map is keyed by arrival version, the same convention as
`tap_grid.version_links` (`LINKS[slug].links[2]` is the step 1 -> 2).
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Final, cast

from django.core.exceptions import ImproperlyConfigured
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError


class _NotConfigurable:
    """The type of `NOT_CONFIGURABLE`: one named constant, never a bool or None."""

    _instance: _NotConfigurable | None = None

    def __new__(cls) -> _NotConfigurable:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "NOT_CONFIGURABLE"

    def __reduce__(self) -> str:
        return "NOT_CONFIGURABLE"


NOT_CONFIGURABLE: Final[_NotConfigurable] = _NotConfigurable()


class _NoSecrets:
    """The type of `NO_SECRETS`: what a component declares when it names no envelope kind.

    An action must make this choice in its class body (req-tap-cares-action-class-1):
    `SECRET_KINDS = {...}` or `SECRETS = NO_SECRETS`, never neither.
    """

    _instance: _NoSecrets | None = None

    def __new__(cls) -> _NoSecrets:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "NO_SECRETS"

    def __reduce__(self) -> str:
        return "NO_SECRETS"


NO_SECRETS: Final[_NoSecrets] = _NoSecrets()

CONFIGURABLE: Final[str] = "configurable"
NOT_CONFIGURABLE_VALUE: Final[str] = "not_configurable"

# Keywords outside the form-safe subset (req-tap-cares-runconfig-schema-2). `dependencies`
# is draft-07's spelling of what 2020-12 split into dependentRequired/dependentSchemas.
FORBIDDEN_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "anyOf",
        "allOf",
        "not",
        "if",
        "then",
        "else",
        "patternProperties",
        "prefixItems",
        "dependentRequired",
        "dependentSchemas",
        "dependencies",
    }
)

_CHOICES_HINT = (
    "declare exactly one of CONFIG_SCHEMA (with CONFIG_SCHEMA_VERSION) or RUN_CONFIGURATION = NOT_CONFIGURABLE"
)


class ConfigurationDeclarationError(ImproperlyConfigured):
    """A collector or emitter class whose run-configuration declaration registration refuses."""


class SettingsInvalidError(ValueError):
    """Settings that fail a component's current schema, or cannot be migrated to it.

    `errors` is a list of `(field_path, message)` pairs, one per failing field; the
    path is dotted (`"scope.regions"`), `""` for the document root.
    """

    def __init__(self, message: str, errors: list[tuple[str, str]] | None = None) -> None:
        super().__init__(message)
        self.errors: list[tuple[str, str]] = errors or []


@dataclass(frozen=True, slots=True)
class Declaration:
    """What one class declared, after registration's checks passed."""

    configurability: str  # CONFIGURABLE | NOT_CONFIGURABLE_VALUE
    schema: dict[str, Any] | None
    schema_id: str
    schema_version: int | None
    migrations: Mapping[int, Callable[[dict[str, Any]], dict[str, Any]]]
    overlap_within_configuration: bool
    overlap_across_configurations: bool
    # Whether the component may import a phase of documents through `ctx.submit_grift_batches`
    # (req-tap-cares-collector-parallel rule 11). Declared by the class as PARALLEL_IMPORT.
    parallel_import: bool = False
    # The envelope kinds a configuration may name, each with the JSON Schema of its data, or None
    # for no data schema (req-tap-cares-runconfig-credential). Empty: no secret_ref is allowed.
    secret_kinds: Mapping[str, dict[str, Any] | None] = field(default_factory=dict)
    # Envelope scopes beyond the component's own plugin scope that a configuration may name, each
    # declared by the class (SECRET_SCOPES); empty: only its own (req-tap-cares-runconfig-credential).
    secret_scopes: frozenset[str] = frozenset()  # TAP-SECRET-FLOW: envelope scope names, never secret material

    @property
    def configurable(self) -> bool:
        return self.configurability == CONFIGURABLE


def _name(cls: type) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"


def _subschemas(schema: Mapping[str, Any], path: str) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """Yield every schema-bearing position, depth first, with a readable path."""
    yield path, schema
    props = schema.get("properties")
    if isinstance(props, Mapping):
        for key, sub in props.items():
            if isinstance(sub, Mapping):
                yield from _subschemas(sub, f"{path}.properties.{key}")
    for keyword in ("items", "additionalProperties", "contains", "propertyNames", "unevaluatedProperties"):
        sub = schema.get(keyword)
        if isinstance(sub, Mapping):
            yield from _subschemas(sub, f"{path}.{keyword}")
    for keyword in ("$defs", "definitions"):
        defs = schema.get(keyword)
        if isinstance(defs, Mapping):
            for key, sub in defs.items():
                if isinstance(sub, Mapping):
                    yield from _subschemas(sub, f"{path}.{keyword}.{key}")
    options = schema.get("oneOf")
    if isinstance(options, list):
        for i, sub in enumerate(options):
            if isinstance(sub, Mapping):
                yield from _subschemas(sub, f"{path}.oneOf[{i}]")


def _check_one_of(options: Any, path: str) -> str | None:
    """A `oneOf` is allowed only as a choice among objects discriminated by a shared `const`."""
    if not isinstance(options, list) or len(options) < 2:
        return f"{path}: oneOf must list two or more object options"
    shared: set[str] | None = None
    for i, opt in enumerate(options):
        if (
            not isinstance(opt, Mapping)
            or opt.get("type") != "object"
            or not isinstance(opt.get("properties"), Mapping)
        ):
            return f"{path}.oneOf[{i}]: every oneOf option must be an object with properties"
        consts = {
            key
            for key, sub in opt["properties"].items()
            if isinstance(sub, Mapping) and "const" in sub and key in (opt.get("required") or [])
        }
        shared = consts if shared is None else shared & consts
    if not shared:
        return f"{path}: oneOf options must share a required property that each sets with a distinct const"
    for key in sorted(shared):
        values = [opt["properties"][key]["const"] for opt in options]
        if len({repr(v) for v in values}) == len(values):
            return None
    return f"{path}: oneOf discriminator const values must differ between options"


def form_safe_violations(schema: Mapping[str, Any]) -> list[str]:
    """Every reason `schema` falls outside the form-safe subset; empty when it is inside.

    req-tap-cares-runconfig-schema-2 and -3: the listed keywords, a `oneOf` that is not
    a const-discriminated choice of objects, and secret-typed fields.
    """
    problems: list[str] = []
    for path, sub in _subschemas(schema, "$"):
        for keyword in sorted(FORBIDDEN_KEYWORDS & set(sub)):
            problems.append(f"{path}: keyword {keyword!r} is outside the form-safe subset")
        if "oneOf" in sub:
            problem = _check_one_of(sub["oneOf"], path)
            if problem:
                problems.append(problem)
        if sub.get("writeOnly") is True:
            problems.append(f"{path}: writeOnly marks a secret, and a secret is never in a configuration")
        if sub.get("format") == "password":
            problems.append(f'{path}: format "password" marks a secret, and a secret is never in a configuration')
    return problems


def load_package_schema(path: Any) -> dict[str, Any]:
    """Load the JSON Schema at a package path, ``"package:relative/path.schema.json"``.

    Raises `ValueError` naming what is wrong: a malformed path, a missing package or file, or a
    document that is not a valid JSON Schema object.
    """
    import importlib.resources
    import json

    if not isinstance(path, str) or ":" not in path:
        raise ValueError(f"is {path!r}; it must be a package path, 'package:relative/path.schema.json'")
    package, _, relative = path.partition(":")
    try:
        text = importlib.resources.files(package).joinpath(relative).read_text()
    except (ModuleNotFoundError, FileNotFoundError, NotADirectoryError, OSError) as exc:
        raise ValueError(f"{path!r} cannot be read: {exc}") from exc
    try:
        schema = json.loads(text)
        if not isinstance(schema, dict):
            raise ValueError("it is not a JSON object")
        Draft202012Validator.check_schema(schema)
    except (ValueError, SchemaError) as exc:
        message = exc.message if isinstance(exc, SchemaError) else str(exc)
        raise ValueError(f"{path!r} is not a valid JSON Schema: {message}") from exc
    return cast("dict[str, Any]", schema)


def check_declaration(cls: type) -> Declaration:
    """Check `cls`'s run-configuration declaration as registration does; return it.

    Raises `ConfigurationDeclarationError` naming the class and every problem found.
    Spec: req-tap-cares-runconfig-schema-1..4, req-tap-cares-runconfig-schema-migration-6,
    req-tap-cares-runconfig-concurrency-1.
    """
    name = _name(cls)
    problems: list[str] = []

    has_schema = hasattr(cls, "CONFIG_SCHEMA")
    has_version = hasattr(cls, "CONFIG_SCHEMA_VERSION")
    has_migrations = hasattr(cls, "CONFIG_MIGRATIONS")
    has_marker = hasattr(cls, "RUN_CONFIGURATION")
    marker = getattr(cls, "RUN_CONFIGURATION", None)

    if has_marker and marker is not NOT_CONFIGURABLE:
        problems.append(f"RUN_CONFIGURATION is {marker!r}; its only value is tap_cares.NOT_CONFIGURABLE")

    for attr in ("OVERLAP_WITHIN_CONFIGURATION", "OVERLAP_ACROSS_CONFIGURATIONS"):
        if not hasattr(cls, attr):
            problems.append(f"{attr} is not declared; declare it True or False (nothing defaults it)")
        elif type(getattr(cls, attr)) is not bool:
            problems.append(f"{attr} is {getattr(cls, attr)!r}; it must be True or False")

    configurable = has_schema or has_version
    if has_marker and configurable:
        problems.append(f"it declares both RUN_CONFIGURATION and CONFIG_SCHEMA/CONFIG_SCHEMA_VERSION; {_CHOICES_HINT}")
    elif not has_marker and not configurable:
        problems.append(f"it declares neither; {_CHOICES_HINT}")
    if has_marker and has_migrations:
        problems.append("CONFIG_MIGRATIONS is declared on a NOT_CONFIGURABLE class")

    schema: dict[str, Any] | None = None
    schema_id = ""
    version: int | None = None
    migrations: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {}

    if configurable and not has_marker:
        if not has_schema:
            problems.append("CONFIG_SCHEMA_VERSION is declared without CONFIG_SCHEMA")
        if not has_version:
            problems.append("CONFIG_SCHEMA is declared without CONFIG_SCHEMA_VERSION")
        raw_version = getattr(cls, "CONFIG_SCHEMA_VERSION", None)
        if has_version and (type(raw_version) is not int or raw_version < 1):
            problems.append(f"CONFIG_SCHEMA_VERSION is {raw_version!r}; it must be an integer of 1 or more")
        elif has_version:
            version = raw_version
        raw_schema = getattr(cls, "CONFIG_SCHEMA", None)
        if has_schema:
            if not isinstance(raw_schema, Mapping):
                problems.append("CONFIG_SCHEMA must be a JSON Schema object")
            else:
                schema = copy.deepcopy(dict(raw_schema))
                if not isinstance(schema.get("$id"), str) or not schema["$id"]:
                    problems.append('CONFIG_SCHEMA has no "$id"')
                else:
                    schema_id = schema["$id"]
                if schema.get("type") != "object":
                    problems.append('CONFIG_SCHEMA\'s top-level "type" must be "object"')
                try:
                    Draft202012Validator.check_schema(schema)
                except SchemaError as exc:
                    problems.append(f"CONFIG_SCHEMA is not a valid JSON Schema: {exc.message}")
                problems.extend(f"CONFIG_SCHEMA {p}" for p in form_safe_violations(schema))
        raw_migrations = getattr(cls, "CONFIG_MIGRATIONS", {})
        if not isinstance(raw_migrations, Mapping):
            problems.append("CONFIG_MIGRATIONS must map each arrival version to a step function")
        else:
            for key, step in raw_migrations.items():
                if type(key) is not int or not callable(step):
                    problems.append(f"CONFIG_MIGRATIONS[{key!r}] must be an int key mapping to a callable step")
            migrations = {k: v for k, v in raw_migrations.items() if type(k) is int and callable(v)}
            if version is not None:
                missing = [v for v in range(2, version + 1) if v not in migrations]
                extra = sorted(k for k in migrations if not 2 <= k <= version)
                problems.extend(f"CONFIG_MIGRATIONS has no step {v - 1}->{v}" for v in missing)
                problems.extend(
                    f"CONFIG_MIGRATIONS[{k}] is outside 2..{version}, the versions a step can arrive at" for k in extra
                )

    raw_kinds = getattr(cls, "SECRET_KINDS", {})
    secret_kinds: dict[str, dict[str, Any] | None] = {}
    if hasattr(cls, "SECRET_KIND"):
        # An emitter declares one kind and its schema's package path (req-tap-cares-v0-emitter-7,
        # req-tap-cares-runconfig-credential); a collector declares a SECRET_KINDS mapping.
        if hasattr(cls, "SECRET_KINDS"):
            problems.append("it declares both SECRET_KIND and SECRET_KINDS; an emitter declares SECRET_KIND only")
        kind = getattr(cls, "SECRET_KIND", None)
        if not isinstance(kind, str) or not kind:
            problems.append(f"SECRET_KIND is {kind!r}; it must name an envelope kind")
        else:
            try:
                secret_kinds[kind] = load_package_schema(getattr(cls, "SECRET_SCHEMA", None))
            except ValueError as exc:
                problems.append(f"SECRET_SCHEMA {exc}")
        raw_kinds = {}
    if hasattr(cls, "SECRETS"):
        # The declared absence of any envelope kind (req-tap-cares-action-class-2).
        if cls.SECRETS is not NO_SECRETS:
            problems.append(f"SECRETS is {cls.SECRETS!r}; its only value is tap_cares.NO_SECRETS")
        if hasattr(cls, "SECRET_KINDS") or hasattr(cls, "SECRET_KIND"):
            problems.append("it declares both a secret kind and SECRETS = NO_SECRETS; choose one")
    if not isinstance(raw_kinds, Mapping):
        problems.append("SECRET_KINDS must map each envelope kind to its data JSON Schema (or None)")
    else:
        for kind, kind_schema in raw_kinds.items():
            if not isinstance(kind, str) or not kind:
                problems.append(f"SECRET_KINDS[{kind!r}] must name an envelope kind")
            elif isinstance(kind_schema, str):
                # A package path, "package:relative/path.schema.json", as an emitter's SECRET_SCHEMA is.
                try:
                    secret_kinds[kind] = load_package_schema(kind_schema)
                except ValueError as exc:
                    problems.append(f"SECRET_KINDS[{kind!r}] {exc}")
            elif kind_schema is not None and not isinstance(kind_schema, dict):
                problems.append(
                    f"SECRET_KINDS[{kind!r}] must map to a JSON Schema object, a package path to one, or None"
                )
            else:
                secret_kinds[kind] = kind_schema

    parallel_import = False
    if hasattr(cls, "PARALLEL_IMPORT"):
        if type(cls.PARALLEL_IMPORT) is not bool:
            problems.append(f"PARALLEL_IMPORT is {cls.PARALLEL_IMPORT!r}; it must be True or False")
        else:
            parallel_import = cls.PARALLEL_IMPORT

    secret_scopes: frozenset[str] = frozenset()
    if hasattr(cls, "SECRET_SCOPES"):
        raw_scopes = cls.SECRET_SCOPES
        if not isinstance(raw_scopes, tuple):
            problems.append(f"SECRET_SCOPES is {raw_scopes!r}; it must be a tuple of envelope scopes")
        else:
            bad = [s for s in raw_scopes if not isinstance(s, str) or not s or ":" in s]
            if bad:
                problems.append(f"SECRET_SCOPES names {bad!r}; each entry is one envelope scope, such as 'shared'")
            elif not raw_scopes:
                problems.append(
                    "SECRET_SCOPES is empty; declare the extra scopes, or leave it out for the own scope only"
                )
            else:
                secret_scopes = frozenset(raw_scopes)
        if not secret_kinds:
            problems.append("SECRET_SCOPES is declared on a component that declares no secret kind")

    from tap_cares.instance_identity import InstanceDeclarationError, declare_kind_instance, instance_fields_of

    for kind, kind_schema in (secret_kinds or {}).items():  # x-tap-instance marks (owner ruling IR5)
        try:
            instance_fields_of(kind_schema)
        except InstanceDeclarationError as exc:
            problems.append(f"secret kind {kind!r}: {exc}")

    if problems:
        raise ConfigurationDeclarationError(f"{name}: run-configuration declaration refused: " + "; ".join(problems))

    from tap.secret_masker import declare_kind_schema

    for kind, kind_schema in secret_kinds.items():  # which fields the masker may leave readable
        declare_kind_schema(kind, kind_schema)
        try:
            declare_kind_instance(kind, kind_schema)  # identical marks across components (IR5)
        except InstanceDeclarationError as exc:
            raise ConfigurationDeclarationError(f"{name}: run-configuration declaration refused: {exc}") from None

    return Declaration(
        configurability=CONFIGURABLE if schema is not None else NOT_CONFIGURABLE_VALUE,
        schema=schema,
        schema_id=schema_id,
        schema_version=version,
        migrations=migrations,
        overlap_within_configuration=cls.OVERLAP_WITHIN_CONFIGURATION,  # type: ignore[attr-defined]
        overlap_across_configurations=cls.OVERLAP_ACROSS_CONFIGURATIONS,  # type: ignore[attr-defined]
        parallel_import=parallel_import,
        secret_kinds=secret_kinds,
        secret_scopes=secret_scopes,
    )


def secret_scope_problem(registry_key: str, secret_ref: str, declaration: Declaration) -> str:
    """Why `secret_ref` is outside the scopes a configuration of `registry_key` may name; "" when inside.

    TAP-IMPLEMENTS: req-tap-cares-runconfig-credential@6f3e6be9c19a/1414bb5983e7 (enforcement) — the one scope rule every write
        path, the list and the run-start check call.

    req-tap-cares-runconfig-credential (owner ruling 2026-11-29, cares-config Q31): a configuration
    names an envelope of its component's own plugin scope (the scope half of the component's
    `scope:key` registry key), or of a scope the component declares in `SECRET_SCOPES`. Nothing is
    shared by inference and there is no default allow-list.
    """
    if not secret_ref or ":" not in secret_ref:
        return ""
    scope = secret_ref.rsplit(":", 1)[0]
    own = registry_key.rsplit(":", 1)[0]
    allowed = {own, *declaration.secret_scopes}
    if scope in allowed:
        return ""
    return (
        f"secret_ref {secret_ref} is in scope {scope!r}; a configuration of {registry_key} names an envelope of "
        f"scope {', '.join(repr(a) for a in sorted(allowed))}, its plugin's own"
        + (" or one it declares in SECRET_SCOPES" if declaration.secret_scopes else "")
        + " (req-tap-cares-runconfig-credential-7)"
    )


def _path(error_path: Any) -> str:
    return ".".join(str(p) for p in error_path)


def validation_errors(declaration: Declaration, settings: Any) -> list[tuple[str, str]]:
    """`(field_path, message)` for each way `settings` fails the declaration's schema.

    A not-configurable declaration accepts only `{}`.
    """
    if not declaration.configurable:
        if settings != {}:
            return [("", "a not-configurable component's settings are always {}")]
        return []
    if declaration.schema is None:  # a configurable declaration always carries its schema
        raise ConfigurationDeclarationError("a configurable declaration has no CONFIG_SCHEMA")
    validator = Draft202012Validator(declaration.schema)
    errors = sorted(validator.iter_errors(settings), key=lambda e: (list(e.absolute_path), e.message))
    return [(_path(e.absolute_path), e.message) for e in errors]


def migrate_settings(declaration: Declaration, settings: dict[str, Any], from_version: int) -> dict[str, Any]:
    """Apply the steps from `from_version` to the current version, then validate.

    Pure: the input is deep-copied and never mutated. Raises `SettingsInvalidError` when
    the configuration is newer than the code, a step is missing or raises, or the result
    fails the current schema (req-tap-cares-runconfig-schema-migration). Never drops a
    field or fills a default on its own.
    """
    if not declaration.configurable or declaration.schema_version is None:
        raise SettingsInvalidError("a not-configurable component has no settings to migrate")
    current = declaration.schema_version
    if type(from_version) is not int or from_version < 1:
        raise SettingsInvalidError(f"schema_version {from_version!r} is not a version")
    if from_version > current:
        raise SettingsInvalidError(
            f"settings are at schema version {from_version}, newer than the code's {current}; a downgrade does not migrate backwards"
        )
    migrated = copy.deepcopy(settings)
    for arrival in range(from_version + 1, current + 1):
        step = declaration.migrations.get(arrival)
        if step is None:
            raise SettingsInvalidError(f"no migration step {arrival - 1}->{arrival}")
        try:
            migrated = step(migrated)
        except Exception as exc:  # a step that raises makes the configuration unmigratable
            raise SettingsInvalidError(
                f"migration step {arrival - 1}->{arrival} raised {type(exc).__name__}: {exc}"
            ) from exc
        if not isinstance(migrated, dict):
            raise SettingsInvalidError(
                f"migration step {arrival - 1}->{arrival} returned {type(migrated).__name__}, not an object"
            )
    errors = validation_errors(declaration, migrated)
    if errors:
        raise SettingsInvalidError(f"settings migrated to version {current} fail the current schema", errors)
    return migrated


# --- Author test helpers (req-tap-cares-runconfig-schema-migration-8) ---


def assert_config_schema(cls: type) -> Declaration:
    """Fail (AssertionError) when registration would refuse `cls`'s declaration."""
    try:
        return check_declaration(cls)
    except ConfigurationDeclarationError as exc:
        raise AssertionError(str(exc)) from exc


def assert_migrates(
    cls: type, from_fixture: Mapping[str, Any], expected: Mapping[str, Any], *, from_version: int = 1
) -> None:
    """Fail when `from_fixture`, migrated from `from_version`, differs from `expected` or fails the schema."""
    declaration = assert_config_schema(cls)
    if not declaration.configurable:
        raise AssertionError(f"{_name(cls)} is NOT_CONFIGURABLE; it has no settings to migrate")
    try:
        migrated = migrate_settings(declaration, dict(from_fixture), from_version)
    except SettingsInvalidError as exc:
        detail = "; ".join(f"{p or '$'}: {m}" for p, m in exc.errors)
        raise AssertionError(f"{_name(cls)}: {exc}" + (f" ({detail})" if detail else "")) from exc
    if migrated != dict(expected):
        raise AssertionError(f"{_name(cls)}: migrated settings {migrated!r} != expected {dict(expected)!r}")
