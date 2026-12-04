"""One trusted-proxy declaration, honoured by gunicorn and Django alike (tap#503, req-tap-serving-proxy-1)."""

from __future__ import annotations

import importlib.util
import os
import re
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from django.http import HttpResponse
from django.test import RequestFactory

from tap import serving
from tap.proxy_trust import UntrustedForwardedHeaderMiddleware

_GUNICORN_CONF = Path(__file__).resolve().parents[2] / "docker" / "gunicorn.conf.py"
HEADER = "HTTP_X_FORWARDED_PROTO,https"
PROXY = "172.18.0.0/16"


def _declared(header: str = "", ips: str = "") -> Any:
    env = {serving.TRUSTED_PROXY_HEADER_ENV: header, serving.TRUSTED_PROXY_IPS_ENV: ips}
    with mock.patch.dict(os.environ, env):
        return serving.trusted_proxy()


def _gunicorn_conf(header: str = "", ips: str = "") -> Any:
    env = {serving.TRUSTED_PROXY_HEADER_ENV: header, serving.TRUSTED_PROXY_IPS_ENV: ips}
    with mock.patch.dict(os.environ, env):
        spec = importlib.util.spec_from_file_location("_tap_gunicorn_conf_proxy", _GUNICORN_CONF)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


def test_nothing_declared_trusts_no_proxy() -> None:
    assert _declared() is None


@pytest.mark.spec("req-tap-serving-proxy-1")
def test_a_full_declaration_parses() -> None:
    proxy = _declared(HEADER, f"{PROXY}, 10.0.0.5")
    assert (proxy.header, proxy.value, proxy.wire_header) == ("HTTP_X_FORWARDED_PROTO", "https", "X-FORWARDED-PROTO")
    assert proxy.trusts("172.18.0.7") and proxy.trusts("10.0.0.5")
    assert not proxy.trusts("203.0.113.9") and not proxy.trusts("not-an-ip")


@pytest.mark.spec("req-tap-serving-proxy-1")
@pytest.mark.parametrize(
    "header,ips",
    [
        (HEADER, ""),  # a header with nobody named: any client could claim HTTPS
        ("", PROXY),  # peers with no header
        ("HTTP_X_FORWARDED_PROTO, ", PROXY),
        (",https", PROXY),
        (HEADER, "*"),
        (HEADER, "0.0.0.0/0"),
        (HEADER, "::/0"),
        (HEADER, "not-an-address"),
        ("REMOTE_ADDR,1.2.3.4", PROXY),  # not a request header
        ("X-Forwarded-Proto,https", PROXY),  # wire form, not META form
    ],
)
def test_a_half_or_open_declaration_is_refused(header: str, ips: str) -> None:
    with pytest.raises(serving.TrustedProxyError):
        _declared(header, ips)


@pytest.mark.spec("req-tap-serving-proxy-1")
def test_gunicorn_honours_no_scheme_header_when_nothing_is_declared() -> None:
    conf = _gunicorn_conf()
    assert conf.secure_scheme_headers == {}
    assert conf.forwarded_allow_ips == "127.0.0.1,::1"


@pytest.mark.spec("req-tap-serving-proxy-1")
def test_gunicorn_reads_the_same_declaration_as_django() -> None:
    conf = _gunicorn_conf(HEADER, PROXY)
    assert conf.secure_scheme_headers == {"X-FORWARDED-PROTO": "https"}
    assert conf.forwarded_allow_ips == PROXY
    assert conf.forwarder_headers == "", "a declared proxy is trusted for the scheme, never the path"


@pytest.mark.spec("req-tap-serving-proxy-1")
def test_the_codespace_declares_its_forwarder_as_the_trusted_peer() -> None:
    """The Codespace sets the header; without peers it would now refuse to start."""
    text = (Path(__file__).resolve().parents[2] / "scripts" / "codespace-env").read_text()
    header = re.search(r"^TAP_SECURE_PROXY_SSL_HEADER=(.+)$", text, re.M)
    ips = re.search(r"^TAP_TRUSTED_PROXY_IPS=(.+)$", text, re.M)
    assert header and ips
    proxy = _declared(header.group(1), ips.group(1))
    assert proxy is not None and proxy.trusts("172.17.0.1")


def _is_secure(settings: Any, *, peer: str, header: str | None, ips: str | None) -> bool:
    proxy = _declared(header or "", ips or "") if header else None
    settings.TAP_TRUSTED_PROXY = proxy
    settings.SECURE_PROXY_SSL_HEADER = (proxy.header, proxy.value) if proxy else None
    request = RequestFactory().get("/", HTTP_X_FORWARDED_PROTO="https", REMOTE_ADDR=peer)
    seen: dict[str, bool] = {}

    def view(req: Any) -> HttpResponse:
        seen["secure"] = req.is_secure()
        return HttpResponse()

    UntrustedForwardedHeaderMiddleware(view)(request)
    return seen["secure"]


@pytest.mark.spec("req-tap-serving-proxy-1")
def test_with_no_proxy_declared_a_forged_header_is_not_believed(settings: Any) -> None:
    assert _is_secure(settings, peer="203.0.113.9", header=None, ips=None) is False


@pytest.mark.spec("req-tap-serving-proxy-1")
def test_the_header_is_believed_only_from_the_declared_proxy(settings: Any) -> None:
    assert _is_secure(settings, peer="172.18.0.7", header=HEADER, ips=PROXY) is True
    assert _is_secure(settings, peer="203.0.113.9", header=HEADER, ips=PROXY) is False
