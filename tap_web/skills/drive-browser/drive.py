#!/usr/bin/env python3
"""Headless-Chromium driver for the running TAP web app (drive-browser skill).

Drives a real browser (Playwright + Chromium) against the running dev server so
you can verify client-side behavior an HTTP fetch can't see — JS rendering,
local-time localization, Tabulator formatters, HTMX swaps.

Two things make it useful for TAP specifically:

* ``--session-stdin`` injects a Django ``sessionid`` cookie, read from stdin so the key is on no
  command line, so auth-walled pages load without driving the Google OIDC flow. Mint one with
  ``mint_session.py``.
* ``--tz`` sets the browser's IANA zone, so viewer-local time rendering
  (spec-web-time-display) is deterministic and provable (render as
  ``America/New_York`` vs ``America/Los_Angeles`` and watch the display shift
  while the UTC ``title``/``datetime`` stay fixed).

**What keeps it on the one origin it was given, and what does not.** ``--url`` must be
``http(s)://localhost:<port>/…``. Its HTTP(S) and WebSocket traffic is then held to that scheme,
host and port by three in-browser layers:

1. **The proxy.** Chromium's proxy is a local port assumed closed (``127.0.0.1:9``, discard; nothing
   reserves it or checks it is closed), and the only bypass is ``localhost:<port>`` itself;
   ``<-loopback>`` removes Chromium's implicit bypass of every loopback address. So an HTTP(S) or
   WebSocket request to another host, or to ``localhost`` on another port, fails to connect, including
   a redirect hop no handler sees. A browser cookie is not port-scoped, so this is the layer that keeps
   the minted session from reaching another local service over HTTP. The proxy is given to Chromium as
   its own ``--proxy-server`` / ``--proxy-bypass-list`` switches, not as Playwright's ``proxy`` launch
   option: Playwright hands that option to its own request client too (the one behind ``route.fetch``),
   whose bypass matcher compares host names only, so ``localhost:<port>`` never matched and every fetch
   went to the dead proxy (tap#2052). Chromium receives the same two switches either way.
2. **The route.** Every request Playwright's context routing sees is checked against the origin; an
   off-origin one is aborted, and a WebSocket off the origin is closed.
3. **Redirects.** Requests on the origin are fetched with redirects off, and a redirect whose target
   leaves the origin is answered with an abort, not followed. That fetch is made by Playwright's request
   client, outside Chromium and so outside layer 1; it is only ever made for a URL layer 2 has already
   allowed, and never follows a redirect, so it reaches the origin and nothing else.

**This is not OS-level egress control.** The three layers govern what Chromium sends through its
proxy and what Playwright's routes see: HTTP(S) and WebSockets. Traffic that takes neither path is not
covered by them. For WebRTC, the launch flags set Chromium's IP-handling policy to
``disable_non_proxied_udp`` (``--force-webrtc-ip-handling-policy``, read by the headless shell
Playwright launches by default, and ``--webrtc-ip-handling-policy``, read by full Chromium), so WebRTC
may use only the proxy, which is dead; that is Chromium's policy, not a check this file makes, and it
has not been exercised against a live browser here. Anything else outside HTTP(S), WebSockets and
WebRTC (a DNS lookup the browser makes, a socket a future API opens) is not confined. Exact
confinement needs a network boundary outside Chromium; this driver does not provide one, which is why
it only ever drives this developer's own local stack.

Every request the layers refuse is listed as ``blocked_requests`` and the run exits 3, whatever else it
printed. Run it through ``scripts/drive-browser``.

Prints the text/title/datetime of every element matching ``--select`` (default
``time``) after JS runs, any console errors, and optionally a full-page
screenshot.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

# write_new.py sits beside this file; it owns how a new output file is created.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from write_new import open_new  # noqa: E402

START_HOST = "localhost"
_DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}
_WS_SCHEME = {"ws": "http", "wss": "https"}
#: Never fetched from the network, so never a way off the origin.
_LOCAL_SCHEMES = frozenset({"data", "blob", "about"})
#: A port nothing listens on: a request sent through it fails to connect instead of leaving.
_DEAD_PROXY_SERVER = "http://127.0.0.1:9"
_REDIRECTS = frozenset({301, 302, 303, 307, 308})


def origin_of(url: str) -> tuple[str, str, int]:
    """(scheme, host, port) of a URL, with WebSocket schemes folded onto their HTTP twins."""
    parts = urlsplit(url)
    scheme = _WS_SCHEME.get(parts.scheme, parts.scheme)
    return scheme, parts.hostname or "", parts.port or _DEFAULT_PORTS.get(parts.scheme, 0)


def allowed_request(url: str, origin: tuple[str, str, int]) -> bool:
    """A request the page may make: the start URL's own origin, or a scheme that never leaves the page."""
    if urlsplit(url).scheme in _LOCAL_SCHEMES:
        return True
    return origin_of(url) == origin


def check_start(url: str) -> tuple[str, str, int]:
    """The origin to stay on; refuses anything but ``http(s)://localhost:<port>``."""
    origin = origin_of(url)
    if origin[0] not in ("http", "https") or origin[1] != START_HOST or not urlsplit(url).port:
        raise SystemExit(f"drive.py drives a local dev stack at http://localhost:<port> only; refusing {url}")
    return origin


#: WebRTC may use only the (dead) proxy, never UDP of its own. The headless shell Playwright launches by
#: default reads the first switch; full Chromium reads the second as its preference; each ignores the other.
WEBRTC_PROXY_ONLY = (
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
)


def launch_options(origin: tuple[str, str, int]) -> dict[str, Any]:
    """Chromium launch options: HTTP(S) and WebSockets go through a dead proxy except this exact
    host:port, and WebRTC may use only that proxy. Not an OS-level egress boundary (module docstring).

    The proxy is Chromium's own switches, the two Playwright would write from a ``proxy`` launch option
    (``crBrowser``/``chromium.ts`` in 1.65), and deliberately not that option: Playwright also applies a
    launch ``proxy`` to the context's request client behind ``route.fetch``, whose bypass check
    (``shouldBypassProxy``) compares host names only, so ``localhost:<port>`` never matches and the
    guard's own fetch of an allowed request went to the dead proxy (tap#2052)."""
    return {
        "args": [
            "--no-sandbox",
            *WEBRTC_PROXY_ONLY,
            f"--proxy-server={_DEAD_PROXY_SERVER}",
            f"--proxy-bypass-list=<-loopback>;{origin[1]}:{origin[2]}",
        ],
    }


def session_cookie(name: str, value: str, origin: tuple[str, str, int]) -> dict[str, Any]:
    """The minted session, bound to the start origin's URL (host-only, never a parent domain)."""
    return {"name": name, "value": value, "url": f"{origin[0]}://{origin[1]}:{origin[2]}", "httpOnly": True}


def redirect_allowed(status: int, location: str | None, request_url: str, origin: tuple[str, str, int]) -> bool:
    """A response may be handed to the browser unless it redirects off the origin."""
    if status not in _REDIRECTS:
        return True
    return bool(location) and allowed_request(urljoin(request_url, location or ""), origin)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--url", required=True, help="Full URL to load, e.g. http://localhost:8030/administrivia/batches")
    ap.add_argument(
        "--session-stdin",
        action="store_true",
        help="Read the minted session key from the first line of stdin (never argv, which `ps` shows); "
        "omit for public pages",
    )
    ap.add_argument(
        "--cookie-name",
        default="sessionid",
        help="Session cookie name — per stack, printed by mint_session.py as SESSIONCOOKIE (tap#773)",
    )
    ap.add_argument(
        "--tz", default="America/New_York", help="IANA timezone the browser reports (default: America/New_York)"
    )
    ap.add_argument("--select", default="time", help="CSS selector to dump text/title/datetime for (default: time)")
    ap.add_argument(
        "--shot",
        default="",
        help="Screenshot file NAME, created new in ./.drive-browser/ before the browser starts; omit to skip",
    )
    ap.add_argument(
        "--wait-ms",
        type=int,
        default=1500,
        help="Extra settle time after networkidle for JS formatters (default: 1500)",
    )
    args = ap.parse_args()
    origin = check_start(args.url)
    session = sys.stdin.readline().strip() if args.session_stdin else ""
    # Created (exclusively, never through a link) before anything runs, and written through this fd.
    shot_fd = open_new(args.shot) if args.shot else None

    # Imported here so the origin policy above can be tested without a browser installed.
    from playwright.sync_api import sync_playwright

    blocked: list[str] = []

    def guard(route: Any) -> None:
        url = route.request.url
        if not allowed_request(url, origin):
            blocked.append(url)
            route.abort("blockedbyclient")
            return
        if urlsplit(url).scheme in _LOCAL_SCHEMES:
            route.continue_()
            return
        # Playwright's request client, not Chromium: it goes direct, so only an allowed URL ever gets here.
        response = route.fetch(max_redirects=0)
        location = response.headers.get("location")
        if redirect_allowed(response.status, location, url, origin):
            route.fulfill(response=response)
        else:
            blocked.append(urljoin(url, location or ""))
            route.abort("blockedbyclient")

    def guard_socket(socket: Any) -> None:
        if allowed_request(socket.url, origin):
            socket.connect_to_server()
        else:
            blocked.append(socket.url)
            socket.close()

    def watch(request: Any) -> None:
        # A request no handler saw (a redirect hop) is still recorded; layer 1 has already failed it.
        if not allowed_request(request.url, origin) and request.url not in blocked:
            blocked.append(request.url)

    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_options(origin))
        ctx = browser.new_context(timezone_id=args.tz, viewport={"width": 1400, "height": 1000})
        ctx.route("**/*", guard)
        ctx.route_web_socket(re.compile(".*"), guard_socket)
        ctx.on("request", watch)
        if session:
            ctx.add_cookies([session_cookie(args.cookie_name, session, origin)])
        page = ctx.new_page()
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.goto(args.url, wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(args.wait_ms)

        hits = page.eval_on_selector_all(
            args.select,
            """els => els.map(e => ({
                text: e.textContent,
                title: e.getAttribute('title'),
                datetime: e.getAttribute('datetime'),
            }))""",
        )
        print(f"TZ={args.tz}  URL={args.url}")
        print(f"console_errors={errors}")
        print(f"blocked_requests={blocked}")
        print(f"match_count[{args.select}]={len(hits)}")
        for h in hits[:15]:
            print("  ", h)
        if shot_fd is not None:
            with os.fdopen(shot_fd, "wb") as shot:
                shot.write(page.screenshot(full_page=True))
            print(f"screenshot=.drive-browser/{args.shot}")
        browser.close()
    if blocked:
        sys.exit(3)


if __name__ == "__main__":
    main()
