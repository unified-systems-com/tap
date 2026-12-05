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
        """Every way this declaration breaks the contract; empty when it holds."""
        if self.mechanism == LISTEN_WEB_SERVICE:
            return ["LISTEN: a web_service listener declares no supervision"] if self.supervision else []
        if self.mechanism == LISTEN_OWN_PROCESS:
            missing = sorted(
                k for k in OWN_PROCESS_SUPERVISION_KEYS if not str(self.supervision.get(k, "") or "").strip()
            )
            extra = sorted(set(self.supervision) - OWN_PROCESS_SUPERVISION_KEYS)
            out = []
            if missing:
                out.append(f"LISTEN: an own_process listener must declare supervision {missing}")
            if extra:
                out.append(f"LISTEN: unknown supervision keys {extra}")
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


def _walk_schema(node: Any) -> Iterator[tuple[str, Any]]:
    """Yield (json-pointer, sub-node) for every object in a schema, the root included."""
    stack: list[tuple[str, Any]] = [("", node)]
    while stack:
        path, value = stack.pop()
        if isinstance(value, dict):
            yield path or "/", value
            for key, sub in value.items():
                stack.append((f"{path}/{key}", sub))
        elif isinstance(value, list):
            for index, sub in enumerate(value):
                stack.append((f"{path}/{index}", sub))


def _schema_problems(attr: str, schema: Any) -> list[str]:
    if not isinstance(schema, dict):
        return [f"{attr} must be a JSON Schema object, not {type(schema).__name__}"]
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        return [
            f"{attr} is not valid JSON Schema at {'/'.join(str(p) for p in exc.absolute_path) or '/'}: {exc.message}"
        ]
    return []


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
    defaults = sorted(path for path, node in _walk_schema(schema) if "default" in node)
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

    TAP-IMPLEMENTS: req-tap-cares-receiver-protocol@21660320c29a/be7954325813 (enforcement) — the one way a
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


def limits_errors(name: str, limits: Any) -> list[str]:
    """Validate operator-set limits against handler ``name``'s limits schema; each error names its path."""
    return _validation_errors(get_protocol_handler(name).cls.LIMITS_SCHEMA, limits)
