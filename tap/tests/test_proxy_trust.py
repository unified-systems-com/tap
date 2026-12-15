"""One trusted-proxy declaration, honoured by gunicorn and Django alike (tap#503, req-tap-serving-proxy-1)."""

from __future__ import annotations

import importlib.util
import os
import re
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.test import RequestFactory

from tap import serving
from tap.proxy_trust import UntrustedForwardedHeaderMiddleware, client_ip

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


# ---------------------------------------------------------------------------
# The client address (tap#706, req-tap-serving-proxy-5/-6).
# ---------------------------------------------------------------------------

_REPO = Path(__file__).resolve().parents[2]
CLIENT = "198.51.100.23"
NGINX = "172.18.0.7"


def _client_ip(settings: Any, *, peer: str, xff: str | None, count: int, ips: str | None = PROXY) -> str:
    settings.TAP_TRUSTED_PROXY = _declared(HEADER, ips) if ips else None
    settings.TAP_TRUSTED_PROXY_COUNT = count
    request = RequestFactory().get("/", REMOTE_ADDR=peer)
    if xff is not None:
        request.META["HTTP_X_FORWARDED_FOR"] = xff
    return client_ip(request)


@pytest.mark.spec("req-tap-serving-proxy-5")
def test_behind_the_counted_proxy_the_client_address_is_the_forwarded_one(settings: Any) -> None:
    assert _client_ip(settings, peer=NGINX, xff=CLIENT, count=1) == CLIENT
    # Two counted proxies: the outer one appended the client, the inner one the outer one.
    assert _client_ip(settings, peer=NGINX, xff=f"203.0.113.250, {CLIENT}, 10.0.1.9", count=2) == CLIENT


@pytest.mark.spec("req-tap-serving-proxy-5")
def test_a_forged_forwarded_for_from_an_undeclared_peer_is_not_believed(settings: Any) -> None:
    assert _client_ip(settings, peer="203.0.113.9", xff=CLIENT, count=1) == "203.0.113.9"


@pytest.mark.spec("req-tap-serving-proxy-5")
def test_with_a_count_of_zero_the_peer_is_the_client(settings: Any) -> None:
    assert _client_ip(settings, peer=NGINX, xff=CLIENT, count=0) == NGINX
    assert _client_ip(settings, peer="203.0.113.9", xff=CLIENT, count=0, ips=None) == "203.0.113.9"


@pytest.mark.spec("req-tap-serving-proxy-5")
@pytest.mark.parametrize("xff", [None, "", " ", "not-an-address", f"{CLIENT}, "])
def test_a_declared_proxy_that_does_not_name_the_client_is_refused(settings: Any, xff: str | None) -> None:
    """Keying on the proxy would put every client in one bucket; refuse instead."""
    with pytest.raises(PermissionDenied):
        _client_ip(settings, peer=NGINX, xff=xff, count=1)


@pytest.mark.spec("req-tap-serving-proxy-5")
def test_a_header_shorter_than_the_count_is_refused(settings: Any) -> None:
    with pytest.raises(PermissionDenied):
        _client_ip(settings, peer=NGINX, xff=CLIENT, count=2)


@pytest.mark.spec("req-tap-serving-proxy-5")
def test_the_middleware_drops_forwarded_for_wherever_it_is_not_believed(settings: Any) -> None:
    seen: dict[str, str | None] = {}

    def view(req: Any) -> HttpResponse:
        seen["xff"] = req.META.get("HTTP_X_FORWARDED_FOR")
        return HttpResponse()

    def run(peer: str, count: int) -> str | None:
        settings.TAP_TRUSTED_PROXY = _declared(HEADER, PROXY)
        settings.TAP_TRUSTED_PROXY_COUNT = count
        request = RequestFactory().get("/", REMOTE_ADDR=peer, HTTP_X_FORWARDED_FOR=CLIENT)
        UntrustedForwardedHeaderMiddleware(view)(request)
        return seen["xff"]

    assert run(NGINX, 1) == CLIENT
    assert run("203.0.113.9", 1) is None
    assert run(NGINX, 0) is None


@pytest.mark.spec("req-tap-serving-proxy-5")
def test_allauth_rate_limits_key_on_the_forwarded_client(settings: Any) -> None:
    """allauth's limiter asks the account adapter; the adapter answers with client_ip."""
    from allauth.core.internal.ratelimit import get_ip

    settings.TAP_TRUSTED_PROXY = _declared(HEADER, PROXY)
    settings.TAP_TRUSTED_PROXY_COUNT = 1
    request = RequestFactory().get("/", REMOTE_ADDR=NGINX, HTTP_X_FORWARDED_FOR=CLIENT)
    assert get_ip(request) == CLIENT
    forged = RequestFactory().get("/", REMOTE_ADDR="203.0.113.9", HTTP_X_FORWARDED_FOR=CLIENT)
    assert get_ip(forged) == "203.0.113.9"
    assert settings.ALLAUTH_TRUSTED_PROXY_COUNT == 0, "allauth's own reading would believe any peer"


@pytest.mark.spec("req-tap-serving-proxy-6")
def test_the_count_is_required_and_strict() -> None:
    proxy = _declared(HEADER, PROXY)
    assert serving.trusted_proxy_count(proxy, "1") == 1
    assert serving.trusted_proxy_count(None, "0") == 0
    for raw in ("", "-1", "01", " 1", "1 ", "one", "1.0"):
        with pytest.raises(serving.TrustedProxyError, match=serving.TRUSTED_PROXY_COUNT_ENV):
            serving.trusted_proxy_count(proxy, raw)
    with mock.patch.dict(os.environ, {}, clear=True):
        with pytest.raises(serving.TrustedProxyError, match="required and has no default"):
            serving.trusted_proxy_count(None)


@pytest.mark.spec("req-tap-serving-proxy-6")
def test_a_count_with_no_proxy_declared_is_refused() -> None:
    with pytest.raises(serving.TrustedProxyError, match=serving.TRUSTED_PROXY_IPS_ENV):
        serving.trusted_proxy_count(None, "1")


@pytest.mark.spec("req-tap-serving-proxy-6")
def test_every_stack_that_runs_the_image_declares_the_count() -> None:
    """The dev compose (which the CI overlay extends) and the Codespace each state a count."""
    compose = (_REPO / "docker-compose.yml").read_text()
    assert re.search(r'^\s+TAP_TRUSTED_PROXY_COUNT: "0"$', compose, re.M), "the dev stack has no proxy"
    codespace = (_REPO / "scripts" / "codespace-env").read_text()
    count = re.search(r"^TAP_TRUSTED_PROXY_COUNT=(.+)$", codespace, re.M)
    ips = re.search(r"^TAP_TRUSTED_PROXY_IPS=(.+)$", codespace, re.M)
    assert count and ips
    assert serving.trusted_proxy_count(_declared(HEADER, ips.group(1)), count.group(1)) == 0


@pytest.mark.spec("req-tap-serving-proxy-6")
def test_the_entrypoint_refuses_a_missing_or_malformed_count() -> None:
    """The entrypoint's shell check accepts exactly what TRUSTED_PROXY_COUNT_PATTERN accepts."""
    text = (_REPO / "docker" / "entrypoint.sh").read_text()
    check = re.search(r'\[\[ ! "\$\{TAP_TRUSTED_PROXY_COUNT:-\}" =~ \^\((.+)\)\$ \]\]', text)
    assert check, "the entrypoint names the count's syntax"
    assert check.group(1) == serving.TRUSTED_PROXY_COUNT_PATTERN
    assert text.index("TAP_TRUSTED_PROXY_COUNT") < text.index("manage.py"), "refused before Django runs"
