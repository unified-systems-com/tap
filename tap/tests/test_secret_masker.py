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
from tap.secret_masker import MASK, ScrubbingFormatter, declare_kind_schema, mask, mask_value, safe_exception_text

TOKEN = "s3cr3t/t0k+en=&x"


@pytest.fixture(autouse=True)
def isolated_masker() -> Iterator[None]:
    """Each test starts empty; the harness puts the session's registrations back afterwards."""
    masker._reset_for_testing()
    yield


def _envelope(data: dict[str, Any], kind: str = "test_kind") -> SecretEnvelope:
    return SecretEnvelope("scope", "key", kind, "", data, {}, Path("/dev/null"))


class TestRegistration:
    def test_building_an_envelope_registers_its_values(self):
        _envelope({"token": TOKEN})
        assert mask(f"auth {TOKEN} ok") == f"auth {MASK} ok"

    def test_a_tap_cares_secret_registers_its_values(self):
        from tap_cares.secrets.models import Secret, SecretRef

        Secret(SecretRef(scope="s", key="k"), "kind", "", {"nested": {"pat": TOKEN}}, {}, Path("/dev/null"))
        assert MASK in mask(TOKEN)

    def test_any_key_name_is_masked_not_only_sensitive_looking_ones(self):
        _envelope({"value": TOKEN, "list": ["other-secret-value"]})
        assert mask(TOKEN) == MASK
        assert mask("other-secret-value") == MASK

    def test_non_string_leaves_are_not_registered(self):
        _envelope({"port": 443, "verify": True})
        assert mask("port 443 True") == "port 443 True"

    def test_nothing_registered_leaves_text_alone(self):
        assert mask("plain text") == "plain text"

    def test_a_runtime_credential_is_masked_once_passed_to_mask_value(self):
        mask_value("minted-session-token")
        assert mask("x-amz-security-token: minted-session-token") == f"x-amz-security-token: {MASK}"

    def test_a_longer_value_is_masked_whole_before_a_shorter_one_inside_it(self):
        _envelope({"a": "abc", "b": "xxabcxx"})
        assert mask("xxabcxx") == MASK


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
        assert mask(f"Authorization: {header}") == f"Authorization: Basic {MASK}"


class TestNotSecretFields:
    SCHEMA = {
        "type": "object",
        "properties": {"token": {"type": "string"}, "base_url": {"type": "string", "x-tap-secret": False}},
    }

    def test_a_field_its_kind_marks_not_secret_stays_readable(self):
        _envelope({"token": TOKEN, "base_url": "https://api.example"})
        assert mask("https://api.example") == MASK  # masked until the kind says otherwise
        declare_kind_schema("test_kind", self.SCHEMA)
        assert mask(f"GET https://api.example {TOKEN}") == f"GET https://api.example {MASK}"

    def test_the_mark_belongs_to_its_kind_only(self):
        _envelope({"base_url": "https://api.example"}, kind="other_kind")
        declare_kind_schema("test_kind", self.SCHEMA)
        assert mask("https://api.example") == MASK

    def test_a_value_secret_in_any_envelope_stays_masked(self):
        _envelope({"base_url": "shared-value"})
        _envelope({"token": "shared-value"}, kind="other_kind")
        declare_kind_schema("test_kind", self.SCHEMA)
        assert mask("shared-value") == MASK

    def test_nested_marks_are_followed(self):
        schema = {"properties": {"tls": {"properties": {"ca": {"x-tap-secret": False}, "key": {}}}}}
        _envelope({"tls": {"ca": "CA-PEM", "key": "KEY-PEM"}})
        declare_kind_schema("test_kind", schema)
        assert mask("CA-PEM KEY-PEM") == f"CA-PEM {MASK}"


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
        logger.info("[0000] token %s in %r", TOKEN, {"t": TOKEN})
        assert TOKEN not in stream.getvalue() and MASK in stream.getvalue()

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
        assert safe_exception_text(RuntimeError(f"bad {TOKEN}")) == f"RuntimeError: bad {MASK}"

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
            assert mask("in us") == f"in {MASK}"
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
