#!/usr/bin/env python3
"""Headless-Chromium driver for the running TAP web app (drive-browser skill).

Drives a real browser (Playwright + Chromium) against the running dev server so
you can verify client-side behavior an HTTP fetch can't see — JS rendering,
local-time localization, Tabulator formatters, HTMX swaps.

Two things make it useful for TAP specifically:

* ``--session`` injects a Django ``sessionid`` cookie so auth-walled pages load
  without driving the Google OIDC flow. Mint one with ``mint_session.py``.
* ``--tz`` sets the browser's IANA zone, so viewer-local time rendering
  (spec-web-time-display) is deterministic and provable (render as
  ``America/New_York`` vs ``America/Los_Angeles`` and watch the display shift
  while the UTC ``title``/``datetime`` stay fixed).

**It stays on the one local origin it was given.** ``--url`` must be a localhost URL, and every
request the page makes afterwards — a redirect, a subresource, a script's fetch, a WebSocket — to
any other scheme, host or port is aborted and listed as ``blocked_requests``. Two layers, so a
request the route handler does not see still fails: the browser's proxy is a closed local port with
only ``localhost`` bypassing it, so nothing reaches another host directly. A run during which any
request left the origin exits 3, whatever else it printed. Run it through ``scripts/drive-browser``.

Prints the text/title/datetime of every element matching ``--select`` (default
``time``) after JS runs, any console errors, and optionally a full-page
screenshot.
"""

from __future__ import annotations

import argparse
import re
import sys
from typing import Any
from urllib.parse import urlsplit

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}
_WS_SCHEME = {"ws": "http", "wss": "https"}
#: Never fetched from the network, so never a way off the origin.
_LOCAL_SCHEMES = frozenset({"data", "blob", "about"})
#: A closed port: anything not bypassed to localhost fails to connect instead of leaving the machine.
_DEAD_PROXY = {"server": "http://127.0.0.1:9", "bypass": "localhost"}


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


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--url", required=True, help="Full URL to load, e.g. http://localhost:8030/administrivia/batches")
    ap.add_argument(
        "--session", default="", help="Django sessionid cookie value (from mint_session.py); omit for public pages"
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
    ap.add_argument("--shot", default="", help="Full-page screenshot output path (.png); omit to skip")
    ap.add_argument(
        "--wait-ms",
        type=int,
        default=1500,
        help="Extra settle time after networkidle for JS formatters (default: 1500)",
    )
    args = ap.parse_args()

    origin = origin_of(args.url)
    if origin[0] not in ("http", "https") or origin[1] not in LOCAL_HOSTS:
        raise SystemExit(f"drive.py drives a local dev stack only; refusing {args.url}")

    # Imported here so the origin policy above can be tested without a browser installed.
    from playwright.sync_api import sync_playwright

    blocked: list[str] = []

    def guard(route: Any) -> None:
        if allowed_request(route.request.url, origin):
            route.continue_()
        else:
            blocked.append(route.request.url)
            route.abort("blockedbyclient")

    def guard_socket(socket: Any) -> None:
        if allowed_request(socket.url, origin):
            socket.connect_to_server()
        else:
            blocked.append(socket.url)
            socket.close()

    def watch(request: Any) -> None:
        # A request the route handler never saw (a redirect hop) is still recorded; the dead proxy
        # has already made it fail.
        if not allowed_request(request.url, origin) and request.url not in blocked:
            blocked.append(request.url)

    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-sandbox"], proxy=_DEAD_PROXY)
        ctx = browser.new_context(timezone_id=args.tz, viewport={"width": 1400, "height": 1000})
        ctx.route("**/*", guard)
        ctx.route_web_socket(re.compile(".*"), guard_socket)
        ctx.on("request", watch)
        if args.session:
            ctx.add_cookies([{"name": args.cookie_name, "value": args.session, "domain": origin[1], "path": "/"}])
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
        if args.shot:
            page.screenshot(path=args.shot, full_page=True)
            print(f"screenshot={args.shot}")
        browser.close()
    if blocked:
        sys.exit(3)


if __name__ == "__main__":
    main()
