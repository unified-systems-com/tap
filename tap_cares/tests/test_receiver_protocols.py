"""The protocol-handler registry and the core ``https`` handler (req-tap-cares-receiver-protocol).

Database-free: registration, the contract's refusals, the ``https`` schemas and the body-size limit.
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tap.pytest_harness import isolated_registry
from tap_cares.receivers import https
from tap_cares.receivers.https import BodyTooLarge, HttpsHandler, read_body
from tap_cares.receivers.protocols import (
    LISTEN_OWN_PROCESS,
    LISTEN_WEB_SERVICE,
    ListenDeclaration,
    ProtocolHandler,
    ProtocolHandlerError,
    UnknownProtocolError,
    get_protocol_handler,
    limits_errors,
    protocol_config_errors,
    protocol_handler_registry,
    register_protocol_handler,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def isolated_handlers() -> Iterator[None]:
    with isolated_registry(protocol_handler_registry):
        yield


class SyslogishHandler(ProtocolHandler):
    """A plugin's handler with every declaration: listens in its own supervised process."""

    PROTOCOL_CONFIG_SCHEMA = {
        "type": "object",
        "additionalProperties": False,
        "required": ["port"],
        "properties": {"port": {"type": "integer", "minimum": 1, "maximum": 65535}},
    }
    LIMITS_SCHEMA = {
        "type": "object",
        "additionalProperties": False,
        "required": ["max_messages_per_window"],
        "properties": {"max_messages_per_window": {"type": "integer", "minimum": 1}},
    }
    LISTEN = ListenDeclaration(
        mechanism=LISTEN_OWN_PROCESS,
        supervision={
            "start": "supervisor program",
            "restart": "on exit",
            "stop": "with the stack",
            "liveness": "heartbeat file",
        },
    )
    LABELS = frozenset({"malformed_frame"})


@pytest.mark.spec("req-tap-cares-receiver-protocol-5")
def test_a_plugin_handler_with_every_declaration_is_registered_and_validates(isolated_handlers: None) -> None:
    register_protocol_handler("syslogish", SyslogishHandler, scope="example_plugin", description="Test plugin handler.")
    assert get_protocol_handler("syslogish").cls is SyslogishHandler
    assert get_protocol_handler("syslogish").scope == "example_plugin"
    assert protocol_config_errors("syslogish", {"port": 514}) == []
    errors = protocol_config_errors("syslogish", {"port": 70000})
    assert errors and errors[0].startswith("port:"), errors


@pytest.mark.spec("req-tap-cares-receiver-protocol-6")
def test_an_incomplete_handler_is_refused_naming_every_missing_declaration(isolated_handlers: None) -> None:
    class Bare(ProtocolHandler):
        pass

    with pytest.raises(ProtocolHandlerError) as excinfo:
        register_protocol_handler("bare", Bare, scope="example_plugin", description="d")
    message = str(excinfo.value)
    for declaration in ("PROTOCOL_CONFIG_SCHEMA", "LIMITS_SCHEMA", "LISTEN", "LABELS"):
        assert declaration in message
    assert "bare" not in protocol_handler_registry


@pytest.mark.spec("req-tap-cares-receiver-protocol-6")
def test_a_duplicate_name_and_a_bad_name_are_refused(isolated_handlers: None) -> None:
    register_protocol_handler("syslogish", SyslogishHandler, scope="example_plugin", description="d")
    with pytest.raises(ProtocolHandlerError, match="already registered by scope 'example_plugin'"):
        register_protocol_handler("syslogish", SyslogishHandler, scope="other_plugin", description="d")
    with pytest.raises(ProtocolHandlerError, match="label pattern"):
        register_protocol_handler("Sys-Log", SyslogishHandler, scope="example_plugin", description="d")


@pytest.mark.spec("req-tap-cares-receiver-protocol-6")
def test_every_problem_is_named_at_once(isolated_handlers: None) -> None:
    class Broken(ProtocolHandler):
        PROTOCOL_CONFIG_SCHEMA = {"type": "no-such-type"}
        LIMITS_SCHEMA = {
            "type": "object",
            "properties": {"a": {"type": "integer", "default": 5}, "b": {"type": "integer"}},
            "required": ["a"],
        }
        LISTEN = ListenDeclaration(mechanism=LISTEN_OWN_PROCESS, supervision={"start": "x"})

    with pytest.raises(ProtocolHandlerError) as excinfo:
        register_protocol_handler("broken", Broken, scope="bad scope!", description="")
    message = str(excinfo.value)
    assert "missing declarations: ['LABELS']" in message
    assert "PROTOCOL_CONFIG_SCHEMA is not valid JSON Schema" in message
    assert "must require every limit; not required: ['b']" in message
    assert "additionalProperties" in message
    assert "carry no default; found at ['/properties/a']" in message
    assert "own_process listener must declare supervision ['liveness', 'restart', 'stop']" in message
    assert "protocol handler scope" in message
    assert "description must be a non-empty string" in message


@pytest.mark.spec("req-tap-cares-receiver-protocol-6")
def test_a_dangling_local_ref_is_refused_at_registration(isolated_handlers: None) -> None:
    """#1699 review, round 2: a ``$ref`` to a missing ``$defs`` target is refused when registering."""

    class DanglingRef(SyslogishHandler):
        PROTOCOL_CONFIG_SCHEMA = {
            "type": "object",
            "additionalProperties": False,
            "required": ["port"],
            "properties": {"port": {"$ref": "#/$defs/missing"}},
            "$defs": {"port": {"type": "integer"}},
        }

    with pytest.raises(
        ProtocolHandlerError, match=r"\$ref that does not resolve at /properties/port: '#/\$defs/missing'"
    ):
        register_protocol_handler("dangling", DanglingRef, scope="example_plugin", description="d")
    assert "dangling" not in protocol_handler_registry

    class ResolvingRef(SyslogishHandler):
        PROTOCOL_CONFIG_SCHEMA = {
            **DanglingRef.PROTOCOL_CONFIG_SCHEMA,
            "properties": {"port": {"$ref": "#/$defs/port"}},
        }

    register_protocol_handler("resolving", ResolvingRef, scope="example_plugin", description="d")
    assert protocol_config_errors("resolving", {"port": 514}) == []
    assert protocol_config_errors("resolving", {"port": "514"}) != []


@pytest.mark.spec("req-tap-cares-receiver-protocol-6")
@pytest.mark.parametrize(
    "ref",
    [
        "#/x-annotation/looks_like_a_schema",  # an object inside a custom annotation keyword
        "#/properties/port/default",  # an object that is a default value, not a schema
        "#/properties/port/examples/0",  # an example value
        "#/x-annotation/flag",  # a boolean that is data, not a boolean schema
    ],
)
def test_a_ref_into_data_is_refused_at_registration(isolated_handlers: None, ref: str) -> None:
    """#1741 review: a ``$ref`` target must sit at a schema position, not merely be an object."""

    class RefIntoData(SyslogishHandler):
        PROTOCOL_CONFIG_SCHEMA = {
            "type": "object",
            "additionalProperties": False,
            "required": ["port"],
            "x-annotation": {"looks_like_a_schema": {"$ref": "#/$defs/missing"}, "flag": False},
            "properties": {
                "port": {"type": "object", "default": {"type": "integer"}, "examples": [{"type": "string"}]},
                "other": {"$ref": ref},
            },
        }

    with pytest.raises(ProtocolHandlerError, match=r"\$ref whose (boolean )?target is not at a schema position"):
        register_protocol_handler("into_data", RefIntoData, scope="example_plugin", description="d")
    assert "into_data" not in protocol_handler_registry


@pytest.mark.spec("req-tap-cares-receiver-protocol-6")
def test_a_ref_to_a_schema_position_is_accepted(isolated_handlers: None) -> None:
    class RefToSchemas(SyslogishHandler):
        PROTOCOL_CONFIG_SCHEMA = {
            "type": "object",
            "additionalProperties": False,
            "required": ["port"],
            "$defs": {"port": {"type": "integer"}, "never": False},
            "properties": {
                "port": {"$ref": "#/$defs/port"},
                "absent": {"$ref": "#/$defs/never"},
                "meta": {"$ref": "https://json-schema.org/draft/2020-12/schema"},
            },
        }

    register_protocol_handler("to_schemas", RefToSchemas, scope="example_plugin", description="d")
    assert protocol_config_errors("to_schemas", {"port": 514}) == []
    assert protocol_config_errors("to_schemas", {"port": 514, "absent": 1}) != []


@pytest.mark.spec("req-tap-cares-receiver-protocol-6")
def test_a_boolean_schema_inside_a_nested_resource_is_accepted(isolated_handlers: None) -> None:
    """#1741 review, round 3: a `$ref` within a nested `$id` resource to that resource's own boolean `$defs` entry."""

    class NestedBoolean(SyslogishHandler):
        PROTOCOL_CONFIG_SCHEMA = {
            "type": "object",
            "additionalProperties": False,
            "required": ["port"],
            "properties": {
                "port": {"type": "integer"},
                "extra": {
                    "$id": "https://tap.example/nested-extra.schema.json",
                    "$defs": {"never": False},
                    "$ref": "#/$defs/never",
                },
            },
        }

    register_protocol_handler("nested_bool", NestedBoolean, scope="example_plugin", description="d")
    assert protocol_config_errors("nested_bool", {"port": 514}) == []
    assert protocol_config_errors("nested_bool", {"port": 514, "extra": 1}) != []

    class NestedDataBoolean(SyslogishHandler):
        PROTOCOL_CONFIG_SCHEMA = {
            "type": "object",
            "properties": {
                "extra": {
                    "$id": "https://tap.example/nested-data.schema.json",
                    "$defs": {"listed": {"enum": [False]}},
                    "$ref": "#/$defs/listed/enum/0",
                },
            },
        }

    # A boolean inside an `enum` list of the nested resource is data, not a schema: still refused.
    with pytest.raises(ProtocolHandlerError, match="boolean target is not at a schema position"):
        register_protocol_handler("nested_data", NestedDataBoolean, scope="example_plugin", description="d")


@pytest.mark.spec("req-tap-cares-receiver-protocol-6")
def test_a_malformed_supervision_is_named_with_every_other_defect(isolated_handlers: None) -> None:
    """#1699 review, round 2: a non-mapping or non-string supervision is a problem, not an AttributeError."""

    class NoneSupervision(SyslogishHandler):
        LISTEN = ListenDeclaration(mechanism=LISTEN_OWN_PROCESS, supervision=None)  # type: ignore[arg-type]
        LABELS = frozenset({"Bad-Label"})

    with pytest.raises(ProtocolHandlerError) as excinfo:
        register_protocol_handler("nonesup", NoneSupervision, scope="example_plugin", description="d")
    message = str(excinfo.value)
    assert "supervision must be a mapping, not NoneType" in message
    assert "LABELS entries do not match" in message

    class NumberSupervision(SyslogishHandler):
        LISTEN = ListenDeclaration(
            mechanism=LISTEN_OWN_PROCESS,
            supervision={"start": 1, "restart": "on exit", "stop": "with the stack", "liveness": "heartbeat"},  # type: ignore[dict-item]
        )
        LABELS = frozenset({"Bad-Label"})

    with pytest.raises(ProtocolHandlerError) as excinfo:
        register_protocol_handler("numsup", NumberSupervision, scope="example_plugin", description="d")
    message = str(excinfo.value)
    assert "own_process listener must declare supervision ['start']" in message
    assert "LABELS entries do not match" in message

    class ListSupervision(SyslogishHandler):
        LISTEN = ListenDeclaration(mechanism=LISTEN_WEB_SERVICE, supervision=["start"])  # type: ignore[arg-type]

    with pytest.raises(ProtocolHandlerError, match="supervision must be a mapping, not list"):
        register_protocol_handler("listsup", ListSupervision, scope="example_plugin", description="d")


@pytest.mark.spec("req-tap-cares-receiver-protocol-6")
def test_a_literal_with_a_default_key_is_not_a_default(isolated_handlers: None) -> None:
    """#1699 review, round 2: ``enum`` and ``const`` literals are data; a ``default`` key in one is allowed."""

    class LiteralDefault(SyslogishHandler):
        LIMITS_SCHEMA = {
            "type": "object",
            "additionalProperties": False,
            "required": ["mode", "shape"],
            "properties": {
                "mode": {"const": {"default": "literal"}},
                "shape": {"enum": [{"default": 1}, {"default": 2}]},
            },
        }

    register_protocol_handler("literal", LiteralDefault, scope="example_plugin", description="d")
    assert limits_errors("literal", {"mode": {"default": "literal"}, "shape": {"default": 2}}) == []

    class RealDefault(SyslogishHandler):
        LIMITS_SCHEMA = {
            **LiteralDefault.LIMITS_SCHEMA,
            "properties": {**LiteralDefault.LIMITS_SCHEMA["properties"], "mode": {"const": 1, "default": 1}},
        }

    with pytest.raises(ProtocolHandlerError, match=r"carry no default; found at \['/properties/mode'\]"):
        register_protocol_handler("realdefault", RealDefault, scope="example_plugin", description="d")


@pytest.mark.spec("req-tap-cares-receiver-protocol-6")
def test_labels_outside_the_label_pattern_are_refused(isolated_handlers: None) -> None:
    class BadLabels(SyslogishHandler):
        LABELS = frozenset({"OK", "fine"})

    with pytest.raises(ProtocolHandlerError, match="LABELS entries do not match") as excinfo:
        register_protocol_handler("badlabels", BadLabels, scope="example_plugin", description="d")
    assert "'OK'" in str(excinfo.value) and "'fine'" not in str(excinfo.value)


@pytest.mark.spec("req-tap-cares-receiver-protocol-6")
def test_a_non_handler_class_is_refused(isolated_handlers: None) -> None:
    with pytest.raises(ProtocolHandlerError, match="not a subclass of ProtocolHandler"):
        register_protocol_handler("plain", object, scope="example_plugin", description="d")  # type: ignore[arg-type]


@pytest.mark.spec("req-tap-cares-receiver-protocol-7")
def test_an_unregistered_protocol_is_named_on_lookup(isolated_handlers: None) -> None:
    with pytest.raises(UnknownProtocolError, match="'smtp'"):
        get_protocol_handler("smtp")


@pytest.mark.spec("req-tap-cares-receiver-protocol-1")
def test_core_registers_https_and_the_registry_names_no_protocol() -> None:
    registration = get_protocol_handler("https")
    assert registration.cls is HttpsHandler
    assert registration.scope == "tap_cares"
    assert HttpsHandler.LISTEN == ListenDeclaration(mechanism=LISTEN_WEB_SERVICE)
    source = (REPO_ROOT / "tap_cares" / "receivers" / "protocols.py").read_text(encoding="utf-8")
    assert not re.search(r"[\"']https[\"']", source), "the registry module must not name a protocol"


@pytest.mark.spec("req-tap-cares-receiver-protocol-1")
def test_https_protocol_config_schema_requires_path_methods_and_resource() -> None:
    good = {"path": "/mcp", "methods": ["POST", "GET"], "resource": True}
    assert protocol_config_errors("https", good) == []
    assert protocol_config_errors("https", {**good, "path": "/two/segments"})
    assert protocol_config_errors("https", {**good, "path": "/Upper"})
    assert protocol_config_errors("https", {**good, "path": "/mcp\n"}), "a trailing newline is not a full match"
    assert protocol_config_errors("https", {**good, "methods": []})
    assert protocol_config_errors("https", {**good, "methods": ["BREW"]})
    assert protocol_config_errors("https", {**good, "extra": 1})
    missing = protocol_config_errors("https", {})
    assert any("'path' is a required property" in e for e in missing)


@pytest.mark.spec("req-tap-cares-receiver-limits-1")
def test_https_max_body_bytes_is_required_with_no_default() -> None:
    schema = HttpsHandler.LIMITS_SCHEMA
    assert "default" not in repr(schema)
    assert schema["required"] == ["max_body_bytes"] == list(schema["properties"])
    assert limits_errors("https", {"max_body_bytes": 1024}) == []
    assert any("'max_body_bytes' is a required property" in e for e in limits_errors("https", {}))
    assert limits_errors("https", {"max_body_bytes": 0})
    assert limits_errors("https", {"max_body_bytes": 1024, "max_in_flight": 4})


@pytest.mark.spec("req-tap-cares-receiver-limits-11")
def test_a_limit_must_be_a_real_int() -> None:
    assert limits_errors("https", {"max_body_bytes": 10.0}), "an integral float is not an int"
    assert limits_errors("https", {"max_body_bytes": True}), "a bool is not an int"
    for bad in (10.0, True, 0, -1):
        environ, stream = _environ(b"x" * 5, content_length=None)
        with pytest.raises(ValueError, match="positive int"):
            read_body(environ, max_body_bytes=bad)  # type: ignore[arg-type]
        assert stream.bytes_read == 0


@pytest.mark.spec("req-tap-cares-receiver-limits-1")
def test_a_limits_schema_with_pattern_properties_is_refused(isolated_handlers: None) -> None:
    class Patterned(SyslogishHandler):
        LIMITS_SCHEMA = {
            **SyslogishHandler.LIMITS_SCHEMA,
            "patternProperties": {"^max_": {"type": "integer", "minimum": 1}},
        }

    with pytest.raises(ProtocolHandlerError, match="not patternProperties"):
        register_protocol_handler("patterned", Patterned, scope="example_plugin", description="d")


class _CountingInput(io.BytesIO):
    """A ``wsgi.input`` that records how many bytes were asked for and returned."""

    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.bytes_read = 0

    def read(self, size: int | None = -1) -> bytes:
        chunk = super().read(size)
        self.bytes_read += len(chunk)
        return chunk


def _environ(body: bytes, *, content_length: str | None) -> tuple[dict[str, object], _CountingInput]:
    stream = _CountingInput(body)
    environ: dict[str, object] = {"wsgi.input": stream}
    if content_length is not None:
        environ["CONTENT_LENGTH"] = content_length
    return environ, stream


@pytest.mark.spec("req-tap-cares-receiver-limits-11")
def test_a_body_within_the_limit_is_read_whole() -> None:
    environ, _ = _environ(b"x" * 10, content_length="10")
    assert read_body(environ, max_body_bytes=10) == b"x" * 10
    environ, _ = _environ(b"x" * 10, content_length=None)
    assert read_body(environ, max_body_bytes=10) == b"x" * 10


@pytest.mark.spec("req-tap-cares-receiver-limits-11")
def test_a_declared_length_over_the_limit_is_refused_before_any_read() -> None:
    environ, stream = _environ(b"x" * 11, content_length="11")
    with pytest.raises(BodyTooLarge, match="max_body_bytes 10") as excinfo:
        read_body(environ, max_body_bytes=10)
    assert excinfo.value.status == 413
    assert excinfo.value.outcome == https.OUTCOME_TOO_LARGE
    assert stream.bytes_read == 0


@pytest.mark.spec("req-tap-cares-receiver-limits-11")
def test_an_undeclared_body_over_the_limit_is_refused_after_limit_plus_one_bytes() -> None:
    environ, stream = _environ(b"x" * 1000, content_length=None)
    with pytest.raises(BodyTooLarge) as excinfo:
        read_body(environ, max_body_bytes=10)
    assert excinfo.value.status == 413
    assert stream.bytes_read == 11


@pytest.mark.spec("req-tap-cares-receiver-limits-11")
def test_a_stream_longer_than_its_declared_length_returns_at_most_limit_plus_one() -> None:
    """A synthetic ``wsgi.input`` that yields more than its ``Content-Length``: the reader takes no more
    than ``max_body_bytes + 1`` bytes from it and refuses.

    This shows the bound on bytes returned to the application by the stream it is given, nothing
    about HTTP framing: gunicorn's own body reader stops exposing bytes at ``Content-Length`` and
    may buffer up to it on its side (#1699 review, round 2).
    """
    environ, stream = _environ(b"x" * 1000, content_length="5")
    with pytest.raises(BodyTooLarge):
        read_body(environ, max_body_bytes=10)
    assert stream.bytes_read == 11
    environ, _ = _environ(b"x" * 10, content_length="not-a-number")
    assert read_body(environ, max_body_bytes=10) == b"x" * 10


class _ShortReadInput(_CountingInput):
    """A ``wsgi.input`` that returns at most three bytes per read, as PEP 3333 allows."""

    def read(self, size: int | None = -1) -> bytes:
        return super().read(min(3, size) if size is not None and size >= 0 else 3)


@pytest.mark.spec("req-tap-cares-receiver-limits-11")
def test_short_reads_do_not_slip_a_body_past_the_limit() -> None:
    stream = _ShortReadInput(b"x" * 1000)
    with pytest.raises(BodyTooLarge):
        read_body({"wsgi.input": stream}, max_body_bytes=10)
    assert stream.bytes_read == 11
    stream = _ShortReadInput(b"x" * 10)
    assert read_body({"wsgi.input": stream}, max_body_bytes=10) == b"x" * 10


class _Chunk(bytes):
    """A chunk that records how it was cut, so the test sees what the reader kept of it."""

    cuts: list[slice] = []

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, slice):
            _Chunk.cuts.append(key)
        return bytes(self)[key]


class _OverlongInput:
    """A ``wsgi.input`` that returns more than it is asked for, every time (tap#1718, point 7)."""

    def __init__(self, size: int) -> None:
        self.size = size
        self.asked: list[int] = []

    def read(self, size: int = -1) -> bytes:
        self.asked.append(size)
        return _Chunk(b"y" * self.size)


@pytest.mark.spec("req-tap-cares-receiver-limits-11")
def test_an_over_long_chunk_is_cut_to_the_bound_before_it_is_kept() -> None:
    _Chunk.cuts = []
    stream = _OverlongInput(5000)
    with pytest.raises(BodyTooLarge):
        read_body({"wsgi.input": stream}, max_body_bytes=10)
    assert stream.asked == [11]
    assert _Chunk.cuts == [slice(None, 11)]  # nothing past max_body_bytes + 1 was held


@pytest.mark.spec("req-tap-cares-receiver-protocol-6")
def test_a_ref_whose_target_is_not_a_schema_is_refused(isolated_handlers: None) -> None:
    """tap#1718, point 1: a JSON Pointer into a non-schema value resolves, but is not a schema."""

    class PointsIntoData(SyslogishHandler):
        PROTOCOL_CONFIG_SCHEMA = {
            "type": "object",
            "additionalProperties": False,
            "required": ["port"],
            "properties": {"port": {"$ref": "#/required"}},
        }

    with pytest.raises(ProtocolHandlerError, match=r"\$ref whose target is not a schema at /properties/port"):
        register_protocol_handler("intodata", PointsIntoData, scope="example_plugin", description="d")

    class PointsToBoolean(SyslogishHandler):
        PROTOCOL_CONFIG_SCHEMA = {
            "type": "object",
            "additionalProperties": False,
            "required": ["port"],
            "properties": {"port": {"$ref": "#/$defs/anything"}},
            "$defs": {"anything": True},
        }

    register_protocol_handler("tobool", PointsToBoolean, scope="example_plugin", description="d")


@pytest.mark.spec("req-tap-cares-receiver-protocol-6")
def test_only_known_schema_keywords_are_walked(isolated_handlers: None) -> None:
    """tap#1718, point 2: a custom annotation keyword holding plain data is not read as a schema."""

    class CustomAnnotation(SyslogishHandler):
        LIMITS_SCHEMA = {
            "type": "object",
            "additionalProperties": False,
            "required": ["max_messages_per_window"],
            "properties": {
                "max_messages_per_window": {
                    "type": "integer",
                    "minimum": 1,
                    "x-operator-note": {"default": 10, "$ref": "#/nowhere"},
                }
            },
        }

    register_protocol_handler("annotated", CustomAnnotation, scope="example_plugin", description="d")

    class NestedDefault(SyslogishHandler):
        LIMITS_SCHEMA = {
            "type": "object",
            "additionalProperties": False,
            "required": ["max_messages_per_window"],
            "properties": {
                "max_messages_per_window": {"allOf": [{"type": "integer", "default": 1}]},
            },
        }

    with pytest.raises(ProtocolHandlerError, match=r"carry no default; found at \['/properties/max_messages_per_window/allOf/0'\]"):
        register_protocol_handler("nested", NestedDefault, scope="example_plugin", description="d")
