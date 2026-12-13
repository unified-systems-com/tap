"""The process-wide secret masker and the `tap` log formatter (req-tap-cares-secrets-masker)."""

from __future__ import annotations

import base64
import io
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus

import pytest

import tap.secret_masker as masker
from tap.logging import build_logging_config
from tap.runtime_secrets import SecretEnvelope
from tap.secret_masker import (
    MASK,
    ScrubbingFormatter,
    declare_kind_schema,
    mask,
    mask_value,
    masked,
    safe_exception_text,
)

TOKEN = "s3cr3t/t0k+en=&x"


@pytest.fixture(autouse=True)
def isolated_masker() -> Iterator[None]:
    """Each test starts empty; the harness puts the session's registrations back afterwards."""
    masker._reset_for_testing()
    yield


def _pem(label: str, body: str) -> str:
    """A PEM block built at run time, so no key-shaped literal sits in the source for a scanner."""
    dashes = "-" * 5
    return f"{dashes}BEGIN {label}{dashes}\n{body}\n{dashes}END {label}{dashes}"


def _envelope(data: dict[str, Any], kind: str = "test_kind") -> SecretEnvelope:
    return SecretEnvelope("scope", "key", kind, "", data, {}, Path("/dev/null"))


class TestRegistration:
    def test_building_an_envelope_registers_its_values(self):
        _envelope({"token": TOKEN})
        assert mask(f"auth {TOKEN} ok") == f"auth {masked('test_kind.token')} ok"

    def test_a_tap_cares_secret_registers_its_values(self):
        from tap_cares.secrets.models import Secret, SecretRef

        Secret(SecretRef(scope="s", key="k"), "kind", "", {"nested": {"pat": TOKEN}}, {}, Path("/dev/null"))
        assert mask(TOKEN) == masked("kind.nested.pat")

    def test_any_key_name_is_masked_not_only_sensitive_looking_ones(self):
        _envelope({"value": TOKEN, "list": ["other-secret-value"]})
        assert mask(TOKEN) == masked("test_kind.value")
        assert mask("other-secret-value") == masked("test_kind.list.[]")

    def test_non_string_leaves_are_not_registered(self):
        _envelope({"port": 443, "verify": True})
        assert mask("port 443 True") == "port 443 True"

    def test_nothing_registered_leaves_text_alone(self):
        assert mask("plain text") == "plain text"

    def test_a_runtime_credential_is_masked_once_passed_to_mask_value(self):
        mask_value("minted-session-token")
        assert mask("x-amz-security-token: minted-session-token") == f"x-amz-security-token: {masked('runtime')}"

    def test_a_longer_value_is_masked_whole_before_a_shorter_one_inside_it(self):
        _envelope({"a": "abc", "b": "xxabcxx"})
        assert mask("xxabcxx") == masked("test_kind.b")


class TestVariants:
    @pytest.mark.parametrize(
        "form",
        [
            TOKEN,
            quote(TOKEN, safe=""),
            quote_plus(TOKEN),
            json.dumps(TOKEN)[1:-1],
            repr(TOKEN)[1:-1],
            base64.b64encode(TOKEN.encode()).decode(),
        ],
    )
    def test_each_encoded_form_is_masked(self, form):
        _envelope({"token": TOKEN})
        assert form not in mask(f"before {form} after")

    def test_a_multiline_key_is_masked_in_its_escaped_form(self):
        pem = "-----BEGIN KEY-----\nAAAA\n-----END KEY-----"
        _envelope({"private_key": pem})
        assert "AAAA" not in mask(repr({"k": pem}))
        assert "AAAA" not in mask(json.dumps({"k": pem}))

    def test_a_basic_auth_header_of_a_user_and_password_pair_is_masked(self):
        _envelope({"username": "svc", "password": "pw-123"})
        header = "Basic " + base64.b64encode(b"svc:pw-123").decode()
        assert mask(f"Authorization: {header}") == f"Authorization: Basic {masked('test_kind.user:password')}"


class TestNotSecretFields:
    SCHEMA = {
        "type": "object",
        "properties": {"token": {"type": "string"}, "base_url": {"type": "string", "x-tap-secret": False}},
    }

    def test_a_field_its_kind_marks_not_secret_stays_readable(self):
        _envelope({"token": TOKEN, "base_url": "https://api.example"})
        assert mask("https://api.example") == masked("test_kind.base_url")  # masked until the kind says otherwise
        declare_kind_schema("test_kind", self.SCHEMA)
        assert mask(f"GET https://api.example {TOKEN}") == f"GET https://api.example {masked('test_kind.token')}"

    def test_the_mark_belongs_to_its_kind_only(self):
        _envelope({"base_url": "https://api.example"}, kind="other_kind")
        declare_kind_schema("test_kind", self.SCHEMA)
        assert mask("https://api.example") == masked("other_kind.base_url")

    def test_a_value_secret_in_any_envelope_stays_masked(self):
        _envelope({"base_url": "shared-value"})
        _envelope({"token": "shared-value"}, kind="other_kind")
        declare_kind_schema("test_kind", self.SCHEMA)
        assert mask("shared-value") == masked("other_kind.token")

    def test_a_second_schema_for_the_kind_cannot_unmask_a_field_the_first_keeps_secret(self):
        # tap#1782: the readable set is the intersection of every schema declared for a kind.
        _envelope({"base_url": "https://api.example"})
        declare_kind_schema("test_kind", {"properties": {"base_url": {"type": "string"}}})
        declare_kind_schema("test_kind", self.SCHEMA)
        assert mask("https://api.example") == masked("test_kind.base_url")

    def test_a_later_stricter_schema_masks_a_field_again(self):
        _envelope({"base_url": "https://api.example"})
        declare_kind_schema("test_kind", self.SCHEMA)
        assert mask("https://api.example") == "https://api.example"
        declare_kind_schema("test_kind", {"properties": {"base_url": {"type": "string"}}})
        assert mask("https://api.example") == masked("test_kind.base_url")

    def test_an_explicit_empty_schema_masks_every_field_of_its_kind(self):
        _envelope({"base_url": "https://api.example"})
        declare_kind_schema("test_kind", self.SCHEMA)
        declare_kind_schema("test_kind", {})
        assert mask("https://api.example") == masked("test_kind.base_url")

    def test_the_same_schema_declared_twice_keeps_its_field_readable(self):
        _envelope({"base_url": "https://api.example"})
        declare_kind_schema("test_kind", self.SCHEMA)
        declare_kind_schema("test_kind", self.SCHEMA)
        assert mask("https://api.example") == "https://api.example"

    def test_nested_marks_are_followed(self):
        schema = {"properties": {"tls": {"properties": {"ca": {"x-tap-secret": False}, "key": {}}}}}
        _envelope({"tls": {"ca": "CA-PEM", "key": "KEY-PEM"}})
        declare_kind_schema("test_kind", schema)
        assert mask("CA-PEM KEY-PEM") == f"CA-PEM {masked('test_kind.tls.key')}"


class TestLogging:
    def _logger(self) -> tuple[logging.Logger, io.StringIO]:
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(ScrubbingFormatter("%(message)s"))
        logger = logging.getLogger("tap.tests.secret_masker")
        logger.handlers = [handler]
        logger.propagate = False
        logger.setLevel(logging.INFO)
        return logger, stream

    def test_message_and_args_are_scrubbed(self):
        _envelope({"token": TOKEN})
        logger, stream = self._logger()
        logger.info("[0000] token %s in %r", TOKEN, {"t": TOKEN})  # nosemgrep — the test logs a fake token to see it masked
        assert TOKEN not in stream.getvalue() and masked("test_kind.token") in stream.getvalue()

    def test_a_traceback_and_its_whole_chain_are_scrubbed(self):
        _envelope({"token": TOKEN})
        logger, stream = self._logger()
        try:
            try:
                raise ValueError(f"401 for url https://x/api?key={quote_plus(TOKEN)}")
            except ValueError as inner:
                raise RuntimeError(f"wrapped {TOKEN}") from inner
        except RuntimeError:
            logger.exception("[0000] failed")
        text = stream.getvalue()
        assert "ValueError" in text and "RuntimeError" in text
        assert TOKEN not in text and quote_plus(TOKEN) not in text

    def test_the_tap_logging_config_uses_the_scrubbing_formatter(self):
        assert build_logging_config([], env={})["formatters"]["tap"]["()"] == "tap.secret_masker.ScrubbingFormatter"

    def test_every_handler_django_applies_writes_through_it(self):
        """The config Django applies at setup: every handler uses the scrubbing `tap` formatter.

        Checked on settings.LOGGING, not the live loggers, which other tests reconfigure.
        """
        from django.conf import settings

        config = settings.LOGGING
        assert config["formatters"]["tap"]["()"] == "tap.secret_masker.ScrubbingFormatter"
        assert config["handlers"] and all(h.get("formatter") == "tap" for h in config["handlers"].values())
        for name, entry in config["loggers"].items():
            assert set(entry.get("handlers", [])) <= set(config["handlers"]), name


class TestSafeExceptionText:
    def test_type_and_message_scrubbed(self):
        _envelope({"token": TOKEN})
        assert safe_exception_text(RuntimeError(f"bad {TOKEN}")) == f"RuntimeError: bad {masked('test_kind.token')}"

    def test_extra_values_are_masked_too(self):
        assert safe_exception_text(RuntimeError("bad unregistered"), [{"t": "unregistered"}]) == (
            f"RuntimeError: bad {MASK}"
        )


class TestMaskedReprs:
    """req-tap-cares-secrets-masker-3: a config or a secret printed whole shows no value."""

    def test_secret_data_repr_shows_keys_only(self):
        from tap_cares.secrets.models import freeze_secret_data

        data = freeze_secret_data({"token": "plain-unregistered-value"})
        assert "plain-unregistered-value" not in repr(data) + str(data) + f"{data}"
        assert dict(data) == {"token": "plain-unregistered-value"} and data["token"] == "plain-unregistered-value"

    def test_emitter_config_repr_omits_secret_data(self):
        import uuid

        from tap_cares.emitters.base import EmitterConfig

        config = EmitterConfig(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), 1, 1, {}, "s:k", {"token": "plain-value"})
        assert "plain-value" not in repr(config)


class TestShortValueWarning:
    """req-tap-cares-secrets-masker-6: masked as always, warned once, never naming the value."""

    def test_a_short_unmarked_value_is_masked_and_warned_once(self, caplog):
        _envelope({"region": "us", "token": TOKEN})
        with caplog.at_level(logging.WARNING, logger="tap.secret_masker"):
            assert mask("in us") == f"in {masked('test_kind.region')}"
            mask("again us")
        warnings = [r for r in caplog.records if "shorter than 8" in r.getMessage()]
        assert len(warnings) == 1
        text = warnings[0].getMessage()
        assert "scope:key" in text and "region" in text and "test_kind" in text
        assert '"us"' not in text and " us " not in text

    def test_a_marked_short_value_is_neither_masked_nor_warned(self, caplog):
        _envelope({"region": "us"})
        declare_kind_schema("test_kind", {"properties": {"region": {"x-tap-secret": False}}})
        with caplog.at_level(logging.WARNING, logger="tap.secret_masker"):
            assert mask("in us") == "in us"
        assert not [r for r in caplog.records if "shorter than 8" in r.getMessage()]

    def test_a_long_value_is_not_warned(self, caplog):
        _envelope({"token": TOKEN})
        with caplog.at_level(logging.WARNING, logger="tap.secret_masker"):
            mask(TOKEN)
        assert not [r for r in caplog.records if "shorter than 8" in r.getMessage()]


class TestQ15Fixes:
    """The second prior-art sweep's findings (owner ruling 2026-11-28, cares-config Q15)."""

    API_TOKEN = "ATATT3xFfGF0-jira-api-token-value"

    # The password starts 0, 1 and 2 bytes into a base64 block for these three users.
    @pytest.mark.parametrize("user", ["svc@x.io", "user@x.io", "admin@x.io"])
    def test_basic_auth_for_a_user_under_any_key_hides_the_password(self, user):
        _envelope({"email": user, "api_token": self.API_TOKEN})
        header = base64.b64encode(f"{user}:{self.API_TOKEN}".encode()).decode()
        text = mask(f"Authorization: Basic {header}")
        assert header not in text and "REDACTED" in text
        # What is left readable is at most the blocks the password shares with the user and the end.
        readable = text.replace("Authorization: Basic ", "").split("***REDACTED")
        leftover = "".join(part.split(")***")[-1] for part in readable)
        assert len(leftover) <= 8

    def test_a_short_value_gets_no_shifted_fragment(self):
        _envelope({"pin": "1234567"})
        from tap.secret_masker import variants

        assert all(len(form) >= 7 for form in variants("1234567"))
        assert mask(base64.b64encode(b"\x00\x001234567").decode()[4:]) == base64.b64encode(b"\x00\x001234567").decode()[4:]

    def test_each_line_of_a_multiline_key_is_masked_alone(self):
        body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7"
        pem = _pem("PRIVATE KEY", f"{body}\nshort")
        _envelope({"private_key": pem})
        assert mask(f"parse error at line 2: {body}") == f"parse error at line 2: {masked('test_kind.private_key')}"
        assert mask("-----BEGIN CERTIFICATE-----") == "-----BEGIN CERTIFICATE-----"

    def test_overlapping_secrets_leave_no_tail(self):
        _envelope({"a": "alpha-bravo-charlie", "b": "charlie-delta-echo"})
        assert mask("x alpha-bravo-charlie-delta-echo y") == f"x {masked('test_kind.a+test_kind.b')} y"

    @pytest.mark.parametrize(
        ("shape", "label"),
        [
            ("ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8", "github-token"),
            ("AKIA" + "ABCDEFGHIJKLMNOP", "aws-access-key-id"),
            ("xoxb-" + "1234567890-abcdefghij", "slack-token"),
        ],
        # Named by label: the default id is the value, which a published test id must not carry (the
        # durations' id scan found these on PR# 1916 - tap). Joined above so no tree scan sees them either.
        ids=["github-token", "aws-access-key-id", "slack-token"],
    )
    def test_an_unregistered_credential_shape_is_masked_by_pattern(self, shape, label):
        assert mask(f"token={shape} next") == f"token={masked(label)} next"

    def test_a_whole_private_key_block_is_masked_by_pattern(self):
        block = _pem("RSA PRIVATE KEY", "MIIEowIBAAKCAQEA")
        assert mask(f"key: {block} done") == f"key: {masked('private-key-block')} done"
        assert mask(f"key: {block!r}") == f"key: '{masked('private-key-block')}'"

    def test_a_mask_names_the_kind_and_field_never_the_value(self):
        _envelope({"token": TOKEN}, kind="jira_token")
        text = mask(f"sent {TOKEN}")
        assert text == "sent ***REDACTED(jira_token.token)***" and TOKEN not in text

    def test_an_unformattable_record_is_written_scrubbed(self, capsys):
        _envelope({"token": TOKEN})
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(ScrubbingFormatter("%(message)s"))
        logger = logging.getLogger("tap.tests.secret_masker.unformattable")
        logger.handlers = [handler]
        logger.propagate = False
        logger.warning("[0000] two args %s %s", TOKEN)  # pylint: disable=logging-too-few-args — one argument short, on purpose
        written = stream.getvalue() + capsys.readouterr().err
        assert TOKEN not in written and "unformattable log record" in written

    def test_an_uncaught_exception_traceback_is_scrubbed(self, capsys):
        from tap.secret_masker import _excepthook

        _envelope({"token": TOKEN})
        try:
            raise RuntimeError(f"401 for {TOKEN}")
        except RuntimeError as exc:
            _excepthook(type(exc), exc, exc.__traceback__)
        err = capsys.readouterr().err
        assert "RuntimeError" in err and TOKEN not in err

    def test_an_uncaught_thread_exception_is_scrubbed(self, capsys):
        import threading

        from tap.secret_masker import install_excepthooks

        _envelope({"token": TOKEN})
        previous = threading.excepthook
        install_excepthooks()
        try:
            thread = threading.Thread(target=lambda: (_ for _ in ()).throw(RuntimeError(f"bad {TOKEN}")))
            thread.start()
            thread.join()
        finally:
            threading.excepthook = previous
        err = capsys.readouterr().err
        assert "RuntimeError" in err and TOKEN not in err

    def test_a_registration_during_a_compile_is_never_lost(self):
        """The compile race: a value registered before `mask` is called is always in its pattern."""
        import threading

        values = [f"race-value-{i:04d}-padding" for i in range(200)]
        errors: list[str] = []

        def register_then_mask(value: str) -> None:
            mask_value(value)
            if value in mask(f"[{value}]"):
                errors.append(value)

        threads = [threading.Thread(target=register_then_mask, args=(v,)) for v in values]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []

    def test_the_source_credential_kind_leaves_host_and_username_readable(self):
        from tap.plugin_source_auth import _DATA_SCHEMA_PATH, GITHUB_PAT_KIND

        declare_kind_schema(GITHUB_PAT_KIND, json.loads(_DATA_SCHEMA_PATH.read_text()))
        _envelope({"token": TOKEN, "host": "github.com", "username": "x-access-token"}, kind=GITHUB_PAT_KIND)
        assert mask(f"github.com x-access-token {TOKEN}") == (
            f"github.com x-access-token {masked(GITHUB_PAT_KIND + '.token')}"
        )


@pytest.mark.spec("req-tap-cares-secrets-masker-7")
class TestEveryRecordMasked:
    """req-tap-cares-secrets-masker-7: every record is masked as it is made, whatever handler writes it."""

    @pytest.fixture
    def plain(self) -> Iterator[tuple[logging.Logger, io.StringIO]]:
        """A logger whose handler is attached now, after boot, with a plain formatter of its own."""
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(logging.Formatter("lib| %(levelname)s %(message)s"))
        logger = logging.getLogger("tap.tests.secret_masker.after_boot")
        logger.handlers = [handler]
        logger.propagate = False
        logger.setLevel(logging.INFO)
        yield logger, stream
        logger.handlers = []

    def test_the_record_factory_is_installed_and_installs_once(self):
        from tap.secret_masker import install_record_masking

        factory = logging.getLogRecordFactory()
        assert getattr(factory, "tap_masking", False), "Django settings did not install record masking"
        install_record_masking()
        assert logging.getLogRecordFactory() is factory

    def test_a_handler_attached_after_boot_writes_masked_lines(self, plain):
        _envelope({"token": TOKEN})
        logger, stream = plain
        logger.warning("[0000] sent %s in %r", TOKEN, {"t": TOKEN})  # nosemgrep — a fake token, to see it masked
        assert (
            stream.getvalue()
            == f"lib| WARNING [0000] sent {masked('test_kind.token')} in {{'t': '{masked('test_kind.token')}'}}\n"
        )

    def test_its_traceback_chain_and_stack_are_masked(self, plain):
        _envelope({"token": TOKEN})
        logger, stream = plain
        try:
            try:
                raise ValueError(f"401 for https://x/api?key={quote_plus(TOKEN)}")
            except ValueError as inner:
                raise RuntimeError(f"wrapped {TOKEN}") from inner
        except RuntimeError:
            logger.exception("[0000] failed")
        mask_value("test_its_traceback_chain_and_stack_are_masked")
        logger.warning("[0000] where", stack_info=True)
        text = stream.getvalue()
        assert "ValueError" in text and "RuntimeError" in text and "Stack (most recent call last)" in text
        assert TOKEN not in text and quote_plus(TOKEN) not in text
        stack = text.split("[0000] where", 1)[1]  # logged after the name was registered
        assert "Stack (most recent call last)" in stack and "test_its_traceback_chain_and_stack_are_masked" not in stack

    def test_a_record_holding_no_value_is_left_as_it_was(self):
        _envelope({"token": TOKEN})
        records: list[logging.LogRecord] = []

        class Keep(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record)

        logger = logging.getLogger("tap.tests.secret_masker.untouched")
        logger.handlers = [Keep()]
        logger.propagate = False
        try:
            logger.warning("[0000] count %d of %s", 3, "rows")
        finally:
            logger.handlers = []
        assert (records[0].msg, records[0].args) == ("[0000] count %d of %s", (3, "rows"))

    def test_an_unformattable_record_is_written_as_its_masked_parts(self, plain, capsys):
        _envelope({"token": TOKEN})
        logger, stream = plain
        logger.warning("[0000] two args %s %s", TOKEN)  # pylint: disable=logging-too-few-args — one short, on purpose
        written = stream.getvalue() + capsys.readouterr().err
        assert TOKEN not in written and "unformattable log record" in written

    def test_a_secret_in_a_traceback_takes_the_raw_exception_off_the_record(self, plain):
        """A handler that formats exc_info itself, not exc_text, must get nothing raw (review of PR# 1884 - tap)."""
        _envelope({"token": TOKEN})
        logger, stream = plain

        class OwnTraceback(logging.Formatter):
            def format(self, record: logging.LogRecord) -> str:
                tb = self.formatException(record.exc_info) if record.exc_info else (record.exc_text or "")
                return f"{record.getMessage()} | {tb}"

        logger.handlers[0].setFormatter(OwnTraceback())
        try:
            raise RuntimeError(f"wrapped {TOKEN}")
        except RuntimeError:
            logger.exception("[0000] failed")
        assert TOKEN not in stream.getvalue() and "RuntimeError" in stream.getvalue()

    def test_a_clean_exception_stays_on_the_record(self):
        records: list[logging.LogRecord] = []

        class Keep(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record)

        logger = logging.getLogger("tap.tests.secret_masker.clean_exception")
        logger.handlers = [Keep()]
        logger.propagate = False
        try:
            try:
                raise ValueError("nothing secret")
            except ValueError:
                logger.exception("[0000] failed")
        finally:
            logger.handlers = []
        assert records[0].exc_info is not None and records[0].exc_text is None

    def test_pyasn1_hexdump_of_a_value_is_masked(self, plain):
        from pyasn1.debug import hexdump  # type: ignore[import-untyped]

        _envelope({"token": TOKEN})
        logger, stream = plain
        logger.warning("[0000] dump %s", hexdump(TOKEN.encode()))
        assert "73 33 63 72" not in stream.getvalue() and masked("test_kind.token") in stream.getvalue()

    def test_an_argument_the_message_never_prints_is_folded_away(self):
        """Review of PR# 1884 - tap: a structured formatter could serialize the raw arguments."""
        _envelope({"token": TOKEN})
        records: list[logging.LogRecord] = []

        class Keep(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record)

        logger = logging.getLogger("tap.tests.secret_masker.unprinted_arg")
        logger.handlers = [Keep()]
        logger.propagate = False
        try:
            logger.warning("[0000] payload sent", {"t": TOKEN})  # pylint: disable=logging-too-many-args — an argument the message never prints, on purpose
        finally:
            logger.handlers = []
        assert records[0].args == () and TOKEN not in repr(records[0].__dict__)

    def test_a_line_logged_from_an_arguments_str_is_masked_too(self, plain):
        """Review of PR# 1884 - tap: only the masker's own warning may pass the re-entry guard."""
        _envelope({"token": TOKEN})
        logger, stream = plain

        class Chatty:
            def __str__(self) -> str:
                logger.warning("[0000] inner %s", TOKEN)
                return "chatty"

        logger.warning("[0000] outer %s", Chatty())
        inner = [line for line in stream.getvalue().splitlines() if "inner" in line]
        assert inner and all(line.endswith(masked("test_kind.token")) for line in inner), stream.getvalue()
        assert TOKEN not in stream.getvalue()

    def test_tap_formatter_writes_nothing_of_the_record_when_the_masker_fails(self, monkeypatch):
        """Review of PR# 1884 - tap: the console formatter's fallback must not raise into handleError."""
        record = logging.LogRecord("tap.tests.x", logging.WARNING, __file__, 1, "[0000] sent %s", (TOKEN,), None)

        def broken(text: str) -> str:
            raise RuntimeError("masker down")

        monkeypatch.setattr(masker, "mask", broken)
        line = ScrubbingFormatter("%(message)s").format(record)
        assert TOKEN not in line and "the masker failed" in line

    def test_the_hex_form_is_masked(self, plain):
        _envelope({"token": TOKEN})
        logger, stream = plain
        logger.warning("[0000] dump %s", TOKEN.encode().hex())
        assert TOKEN.encode().hex() not in stream.getvalue() and masked("test_kind.token") in stream.getvalue()

    def test_a_masker_failure_writes_nothing_of_the_record_and_never_raises(self, plain, monkeypatch):
        _envelope({"token": TOKEN})
        logger, stream = plain

        def broken(text: str) -> str:
            raise RuntimeError("masker down")

        monkeypatch.setattr(masker, "mask", broken)
        logger.warning("[0000] sent %s", TOKEN)
        assert TOKEN not in stream.getvalue() and "the masker failed" in stream.getvalue()

    def test_a_line_the_masker_logs_while_masking_does_not_recurse(self, plain):
        """A short value's one-time warning is logged from inside the first mask; it must not loop."""
        _envelope({"pin": "ab12"})
        logger, stream = plain
        logger.warning("[0000] pin %s", "ab12")
        assert "ab12" not in stream.getvalue() and masked("test_kind.pin") in stream.getvalue()
