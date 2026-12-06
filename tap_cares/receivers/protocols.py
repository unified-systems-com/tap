"""The protocol-handler registry and the handler contract (req-tap-cares-receiver-protocol).

A protocol handler is the code that listens for one protocol and hands each request to the core
gate. Handlers are pluggable: core and plugins register them from ``AppConfig.ready()`` through
:func:`register_protocol_handler`, into a registry of their own, separate from the receiver
registry. Core ships one, ``https`` (``tap_cares.receivers.https``).

Every handler, core's or a plugin's, declares the whole contract, and registration refuses a
handler missing any of it, naming every problem at once (``req-tap-cares-receiver-protocol-6``):

- ``PROTOCOL_CONFIG_SCHEMA``: the JSON Schema a receiver's ``PROTOCOL_CONFIG`` is validated against;
- ``LIMITS_SCHEMA``: the JSON Schema for the operator-set limits, every limit required and none
  with a ``default`` (``req-tap-cares-receiver-limits-1``);
- ``LISTEN``: how it listens — mounted on the existing web service, or its own supervised process;
- ``LABELS``: the outcome and reason labels it may itself report, under the label rule.

No code in this module names a protocol: what makes ``https`` special lives in its own module.

A ``serving_guarantees()`` declaration (what a handler reports about the layer it runs on: a body-read
deadline, a disconnect signal, the worker timeout and kill latency) is Backlog, owner ruling
2026-12-05, Q70: "working first, lock down later".
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, Final

from django.core.exceptions import ImproperlyConfigured
from jsonschema import Draft202012Validator, validators
from jsonschema.exceptions import SchemaError

# The metaschema registry jsonschema's own validators resolve against, so a reference resolves here
# exactly when it would on first use.
from jsonschema.validators import SPECIFICATIONS
from referencing import Resource
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012

from tap.registry import Registry, validate_scoped_token

#: The label rule of ``req-tap-cares-receiver-context``: a handler's registered name and every
#: label it declares match this.
LABEL_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")

#: ``LISTEN`` mechanisms. An open list with conventions; these are the two the spec names.
LISTEN_WEB_SERVICE: Final = "web_service"
LISTEN_OWN_PROCESS: Final = "own_process"

#: What an own-process listener must say about its supervision (``req-tap-cares-receiver-protocol``,
#: the ``listen`` row): how it is started, restarted, stopped with the stack, and how its liveness
#: is seen.
OWN_PROCESS_SUPERVISION_KEYS: Final = frozenset({"start", "restart", "stop", "liveness"})


class ProtocolHandlerError(ImproperlyConfigured):
    """A protocol handler, or its registration, breaks the contract. The message names every problem."""


class UnknownProtocolError(LookupError):
    """No protocol handler is registered under the name asked for."""


@dataclass(frozen=True)
class ListenDeclaration:
    """How a handler listens (the ``listen`` row of the handler contract).

    ``mechanism`` is ``web_service`` (mounts on TAP's existing web service, as ``https`` does) or
    ``own_process`` (runs its own listener process). An own-process listener declares its
    ``supervision``: one non-empty description for each of ``start``, ``restart``, ``stop`` and
    ``liveness``. A web-service listener declares none, because the web service is supervised already.
    """

    mechanism: str
    supervision: Mapping[str, str] = field(default_factory=dict)

    def problems(self) -> list[str]:
        """Every way this declaration breaks the contract; empty when it holds.

        A malformed ``supervision`` (``None``, a list, any non-mapping) is reported as a problem, never
        raised, so registration's one refusal still names every other defect (#1699 review, round 2).
        """
        if not isinstance(self.supervision, Mapping):
            return [f"LISTEN: supervision must be a mapping, not {type(self.supervision).__name__}"]
        if self.mechanism == LISTEN_WEB_SERVICE:
            return ["LISTEN: a web_service listener declares no supervision"] if self.supervision else []
        if self.mechanism == LISTEN_OWN_PROCESS:
            # A description is a non-empty string; a number is not one, though it stringifies non-empty.
            missing = sorted(
                k
                for k in OWN_PROCESS_SUPERVISION_KEYS
                if not (isinstance(self.supervision.get(k), str) and self.supervision[k].strip())
            )
            extra = sorted(repr(k) for k in set(self.supervision) - OWN_PROCESS_SUPERVISION_KEYS)
            out = []
            if missing:
                out.append(f"LISTEN: an own_process listener must declare supervision {missing}")
            if extra:
                out.append(f"LISTEN: unknown supervision keys [{', '.join(extra)}]")
            return out
        return [f"LISTEN: mechanism {self.mechanism!r} is not one of {[LISTEN_WEB_SERVICE, LISTEN_OWN_PROCESS]}"]


class ProtocolHandler:
    """Base class of every protocol handler. It supplies no declaration: each subclass makes all of them.

    A subclass sets ``PROTOCOL_CONFIG_SCHEMA``, ``LIMITS_SCHEMA``, ``LISTEN`` and ``LABELS`` in its
    own body. Nothing here gives any of them a value, so a missing one is missing, never silently inherited (explicit over silent defaults).
    """

    PROTOCOL_CONFIG_SCHEMA: ClassVar[dict[str, Any]]
    LIMITS_SCHEMA: ClassVar[dict[str, Any]]
    LISTEN: ClassVar[ListenDeclaration]
    LABELS: ClassVar[frozenset[str]]


#: The declarations of the contract, in the order a refusal names them.
REQUIRED_DECLARATIONS: Final = ("PROTOCOL_CONFIG_SCHEMA", "LIMITS_SCHEMA", "LISTEN", "LABELS")


@dataclass(frozen=True)
class ProtocolHandlerRegistration:
    """One registered handler: its name, class, the registering app's scope and a description."""

    name: str
    cls: type[ProtocolHandler]
    scope: str
    description: str


protocol_handler_registry: Registry[ProtocolHandlerRegistration] = Registry(
    "protocol_handler",
    title="Protocol Handler Registry",
    description="Registered CARES receiver protocol handlers, by protocol name (req-tap-cares-receiver-protocol).",
)


#: The Draft 2020-12 keywords whose value is one schema (core, applicator, unevaluated and content
#: vocabularies). The walk descends only into known schema positions, an allowlist: a custom
#: annotation keyword may hold plain data, and a key such as ``default`` or ``$ref`` inside it is not
#: a schema annotation (tap#1718, point 2).
_SCHEMA_KEYWORDS: Final = frozenset(
    {
        "additionalProperties",
        "propertyNames",
        "items",
        "contains",
        "if",
        "then",
        "else",
        "not",
        "unevaluatedItems",
        "unevaluatedProperties",
        "contentSchema",
    }
)

#: Keywords whose value is an array of schemas.
_SCHEMA_ARRAY_KEYWORDS: Final = frozenset({"allOf", "anyOf", "oneOf", "prefixItems"})

#: Keywords whose value maps names to schemas: the map's own keys are property or definition names,
#: not keywords, and each of its values is a schema. ``definitions`` is the pre-2019 spelling of
#: ``$defs``, which ``$ref`` still resolves into.
_SCHEMA_MAP_KEYWORDS: Final = frozenset({"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"})


def _walk_schema(node: Any) -> Iterator[tuple[str, dict[str, Any], tuple[dict[str, Any], ...]]]:
    """Yield every schema object in a schema, the root included, with its path and its ``$id`` scopes.

    Each item is (json-pointer, schema object, the schema objects from the root down to it, itself
    included, that carry an ``$id``). Only schema positions are yielded: the walk descends only under
    the 2020-12 keywords whose value is a schema, an array of schemas or a name map of schemas, so
    the literal values of ``enum``, ``const``, ``examples``, ``default`` or a custom annotation keyword
    are never read as schemas (#1699 review, round 2; tap#1718, point 2).
    """
    for tokens, value, scopes in _walk_positions(node):
        if isinstance(value, dict):  # a boolean schema has no keywords
            yield "/" + "/".join(tokens), value, scopes


def _walk_positions(node: Any) -> Iterator[tuple[tuple[str, ...], Any, tuple[dict[str, Any], ...]]]:
    """Every schema position in a schema, objects and booleans alike, as JSON Pointer tokens."""
    stack: list[tuple[tuple[str, ...], Any, tuple[dict[str, Any], ...]]] = [((), node, ())]
    while stack:
        tokens, value, scopes = stack.pop()
        if not isinstance(value, dict):
            if isinstance(value, bool):
                yield tokens, value, scopes
            continue
        own = (*scopes, value) if isinstance(value.get("$id"), str) else scopes
        yield tokens, value, own
        for key, sub in value.items():
            if key in _SCHEMA_KEYWORDS:
                stack.append(((*tokens, key), sub, own))
            elif key in _SCHEMA_ARRAY_KEYWORDS and isinstance(sub, list):
                stack.extend(((*tokens, key, str(i)), item, own) for i, item in enumerate(sub))
            elif key in _SCHEMA_MAP_KEYWORDS and isinstance(sub, dict):
                stack.extend(((*tokens, key, str(name)), item, own) for name, item in sub.items())


def _every_object(node: Any) -> set[int]:
    """The identity of every JSON object and array anywhere in ``node``, schema position or plain data."""
    seen: set[int] = set()
    stack = [node]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            seen.add(id(value))
            stack.extend(value.values())
        elif isinstance(value, list):
            seen.add(id(value))
            stack.extend(value)
    return seen


def _local_pointer(ref: str) -> tuple[str, ...] | None:
    """The JSON Pointer tokens of a same-document ``#/...`` reference, or None for any other form."""
    from urllib.parse import unquote

    if not ref.startswith("#"):
        return None
    fragment = unquote(ref[1:])
    if fragment == "":
        return ()
    if not fragment.startswith("/"):
        return None  # an anchor, not a pointer
    return tuple(token.replace("~1", "/").replace("~0", "~") for token in fragment[1:].split("/"))


def _boolean_slots(schema: Any, positions: list[tuple[tuple[str, ...], Any, Any]]) -> set[tuple[int, str]]:
    """Every boolean schema position, as (identity of the object or array holding it, its key there)."""
    slots: set[tuple[int, str]] = set()
    for tokens, value, _scopes in positions:
        if not isinstance(value, bool) or not tokens:
            continue
        container: Any = schema
        for token in tokens[:-1]:
            container = container[int(token)] if isinstance(container, list) else container[token]
        slots.add((id(container), tokens[-1]))
    return slots


def _boolean_at_schema_position(resolver: Any, ref: str, slots: set[tuple[int, str]], in_document: set[int]) -> bool:
    """Whether ``ref``, which resolved to a boolean, names a boolean at a schema position.

    The reference's JSON Pointer, less its last token, is resolved with the same resolver (so in the
    same ``$id`` scope); the container it reaches and that last token must be a boolean schema position
    of this schema. A container outside this schema is a metaschema's, where a boolean is a schema.
    """
    from urllib.parse import quote

    base, sep, fragment = ref.partition("#")
    pointer = _local_pointer("#" + fragment) if sep else None
    if not pointer:
        return False  # an anchor names an object, and a whole resource is never a boolean here
    parent = "/".join(quote(t.replace("~", "~0").replace("/", "~1"), safe="") for t in pointer[:-1])
    try:
        container = resolver.lookup(f"{base}#/{parent}" if parent else f"{base}#").contents
    except Unresolvable:
        return False
    if id(container) not in in_document:
        return True
    return (id(container), pointer[-1]) in slots


def _ref_problems(attr: str, schema: dict[str, Any]) -> list[str]:
    """Every ``$ref`` in ``schema`` that does not resolve to a schema, so a dangling one is refused at registration.

    Resolves each reference as validation would, against the schema itself and the JSON Schema
    metaschemas, within the ``$id`` scopes enclosing it; nothing is fetched. Without this a schema
    with a dangling local ``$ref`` passes the metaschema check and raises on first use (#1699 review,
    round 2).
    """
    root = Resource.from_contents(schema, default_specification=DRAFT202012)
    positions = list(_walk_positions(schema))
    schema_objects = {id(value) for _t, value, _s in positions if isinstance(value, dict)}
    boolean_slots = _boolean_slots(schema, positions)
    in_document = _every_object(schema)
    out = []
    for path, node, scopes in _walk_schema(schema):
        ref = node.get("$ref")
        if not isinstance(ref, str):
            continue
        resolver = SPECIFICATIONS.resolver_with_root(root)
        for scope in scopes:
            if scope is not schema:
                resolver = resolver.in_subresource(Resource.from_contents(scope, default_specification=DRAFT202012))
        try:
            resolved = resolver.lookup(ref)
        except Unresolvable as exc:
            out.append(f"{attr} has a $ref that does not resolve at {path}: {ref!r} ({type(exc).__name__})")
            continue
        # A reference may resolve to a value that is not a schema (a JSON Pointer into an `enum`
        # list, say); a schema is an object or a boolean (tap#1718, point 1).
        target = resolved.contents
        if not isinstance(target, (dict, bool)):
            out.append(
                f"{attr} has a $ref whose target is not a schema at {path}: {ref!r} "
                f"resolves to a {type(target).__name__}"
            )
            continue
        # The target must be a schema, not merely an object: one inside this schema must sit at a
        # schema position (where the walk and the metaschema check reached it), never inside an
        # annotation's or `default`'s data; one in a metaschema is checked as a schema (#1741 review).
        if isinstance(target, bool):
            # A boolean has no identity of its own, so its place is found through the object or array
            # that holds it, resolved in the same `$id` scope the reference was (round 3 of #1741: a
            # valid boolean schema reached inside a nested `$id` resource is accepted).
            if not _boolean_at_schema_position(resolver, ref, boolean_slots, in_document):
                out.append(
                    f"{attr} has a $ref whose boolean target is not at a schema position of this schema at {path}: {ref!r}"
                )
        elif id(target) in in_document:
            if id(target) not in schema_objects:
                out.append(f"{attr} has a $ref whose target is not at a schema position at {path}: {ref!r}")
        else:
            try:
                Draft202012Validator.check_schema(target)
            except SchemaError as exc:
                out.append(f"{attr} has a $ref whose target is not a valid schema at {path}: {ref!r} ({exc.message})")
    return sorted(out)


def _schema_problems(attr: str, schema: Any) -> list[str]:
    if not isinstance(schema, dict):
        return [f"{attr} must be a JSON Schema object, not {type(schema).__name__}"]
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        return [
            f"{attr} is not valid JSON Schema at {'/'.join(str(p) for p in exc.absolute_path) or '/'}: {exc.message}"
        ]
    return _ref_problems(attr, schema)


def limits_schema_problems(schema: dict[str, Any]) -> list[str]:
    """Every way a limits schema breaks "every limit required, none with a default".

    The limits are the operator's settings, with no value in code (``req-tap-cares-receiver-limits-1``):
    the schema is an object, closed (``additionalProperties: false``), names at least one limit, requires
    every limit it names, and carries no ``default`` anywhere.
    """
    out = []
    if schema.get("type") != "object":
        out.append('LIMITS_SCHEMA must be {"type": "object"}')
    properties = schema.get("properties")
    if not isinstance(properties, dict) or not properties:
        out.append("LIMITS_SCHEMA must name at least one limit under properties")
        properties = {}
    required = schema.get("required", [])
    unrequired = sorted(set(properties) - set(required if isinstance(required, list) else []))
    if unrequired:
        out.append(f"LIMITS_SCHEMA must require every limit; not required: {unrequired}")
    if schema.get("additionalProperties") is not False:
        out.append("LIMITS_SCHEMA must set additionalProperties to false")
    # With additionalProperties false, patternProperties is the one other way to admit a key, and a
    # key it admits is optional: every limit must be named under properties instead.
    if "patternProperties" in schema:
        out.append("LIMITS_SCHEMA must name every limit under properties, not patternProperties")
    defaults = sorted(path for path, node, _scopes in _walk_schema(schema) if "default" in node)
    if defaults:
        out.append(f"LIMITS_SCHEMA must carry no default; found at {defaults}")
    return out


def handler_problems(name: str, cls: Any) -> list[str]:
    """Every way ``cls`` registered as ``name`` breaks the handler contract; empty when it holds.

    Reads the declarations from the class's own body and its ``ProtocolHandler`` subclasses only;
    ``ProtocolHandler`` itself supplies none.
    """
    problems: list[str] = []
    if not isinstance(name, str) or not LABEL_PATTERN.fullmatch(name):
        problems.append(f"name {name!r} does not match the label pattern {LABEL_PATTERN.pattern}")
    if not (isinstance(cls, type) and issubclass(cls, ProtocolHandler)):
        problems.append(f"{cls!r} is not a subclass of ProtocolHandler")
        return problems

    missing = [attr for attr in REQUIRED_DECLARATIONS if not hasattr(cls, attr)]
    if missing:
        problems.append(f"missing declarations: {missing}")

    if hasattr(cls, "PROTOCOL_CONFIG_SCHEMA"):
        problems += _schema_problems("PROTOCOL_CONFIG_SCHEMA", cls.PROTOCOL_CONFIG_SCHEMA)
    if hasattr(cls, "LIMITS_SCHEMA"):
        schema_errors = _schema_problems("LIMITS_SCHEMA", cls.LIMITS_SCHEMA)
        problems += schema_errors or limits_schema_problems(cls.LIMITS_SCHEMA)
    if hasattr(cls, "LISTEN"):
        if isinstance(cls.LISTEN, ListenDeclaration):
            problems += cls.LISTEN.problems()
        else:
            problems.append("LISTEN must be a ListenDeclaration")
    if hasattr(cls, "LABELS"):
        labels = cls.LABELS
        if not isinstance(labels, frozenset):
            problems.append("LABELS must be a frozenset of labels (an empty one is a valid declaration)")
        else:
            bad = sorted(
                repr(label) for label in labels if not (isinstance(label, str) and LABEL_PATTERN.fullmatch(label))
            )
            if bad:
                problems.append(f"LABELS entries do not match the label pattern {LABEL_PATTERN.pattern}: {bad}")
    return problems


def register_protocol_handler(name: str, cls: type[ProtocolHandler], *, scope: str, description: str) -> None:
    """Register a protocol handler under ``name``, from ``AppConfig.ready()``. Writes no grid node.

    Refuses, naming every problem at once: a handler missing any declaration of the contract, a
    schema that is not valid JSON Schema, a limits schema with an unrequired limit or a default, a
    ``name`` that does not match the label pattern or is already registered, a malformed ``scope``,
    and an empty ``description``.

    TAP-IMPLEMENTS: req-tap-cares-receiver-protocol@4a77d261bc01/be7954325813 (enforcement) — the one way a
        handler, core's or a plugin's, enters the protocol-handler registry, refused unless it
        declares the whole contract.

    Raises:
        ProtocolHandlerError: listing every problem found.
    """
    problems = handler_problems(name, cls)
    try:
        validate_scoped_token(scope, error_cls=ValueError, label="protocol handler scope")
    except ValueError as exc:
        problems.append(str(exc))
    if not isinstance(description, str) or not description.strip():
        problems.append("description must be a non-empty string")
    if isinstance(name, str) and name in protocol_handler_registry:
        existing = protocol_handler_registry.get(name)
        problems.append(f"name {name!r} is already registered by scope {existing.scope!r}")
    if problems:
        raise ProtocolHandlerError(
            f"register_protocol_handler({name!r}, {getattr(cls, '__qualname__', cls)!r}) refused: "
            + "; ".join(problems)
        )
    protocol_handler_registry.register(
        name, ProtocolHandlerRegistration(name=name, cls=cls, scope=scope, description=description)
    )


def get_protocol_handler(name: str) -> ProtocolHandlerRegistration:
    """Return the registration for ``name``.

    Raises:
        UnknownProtocolError: naming the protocol and the registered ones, when none is registered.
    """
    registration = protocol_handler_registry.get_optional(name)
    if registration is None:
        raise UnknownProtocolError(
            f"no protocol handler is registered as {name!r}; registered: {protocol_handler_registry.keys()}"
        )
    return registration


#: Draft 2020-12 with ``integer`` meaning a real ``int``: JSON Schema counts ``10.0`` as an integer,
#: and a limit such as ``max_body_bytes`` is used as a byte count. ``bool`` is refused already.
_StrictIntValidator = validators.extend(
    Draft202012Validator,
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine(
        "integer", lambda _checker, instance: type(instance) is int
    ),
)


def _validation_errors(schema: dict[str, Any], instance: Any) -> list[str]:
    validator = _StrictIntValidator(schema)
    return [
        f"{'/'.join(str(p) for p in err.absolute_path) or '/'}: {err.message}"
        for err in sorted(validator.iter_errors(instance), key=lambda e: list(map(str, e.absolute_path)))
    ]


def protocol_config_errors(name: str, config: Any) -> list[str]:
    """Validate a receiver's ``PROTOCOL_CONFIG`` against handler ``name``'s schema; each error names its path."""
    return _validation_errors(get_protocol_handler(name).cls.PROTOCOL_CONFIG_SCHEMA, config)


def limits_errors(name: str, limits: Any, *, require_all: bool = True) -> list[str]:
    """Validate operator-set limits against handler ``name``'s limits schema; each error names its path.

    ``require_all=False`` checks only the limits given, so a configuration may be saved before every
    limit is set; activation checks with every limit required (req-tap-cares-receiver-limits-1).
    """
    schema = get_protocol_handler(name).cls.LIMITS_SCHEMA
    if not require_all:
        schema = {k: v for k, v in schema.items() if k != "required"}
    return _validation_errors(schema, limits)
