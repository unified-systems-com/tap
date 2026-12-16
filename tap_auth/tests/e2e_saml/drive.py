"""Drive a real browser through a SAML sign-in against the lane's Keycloak (req-tap-auth-saml-e2e).

Run by scripts/saml-e2e with the drive-browser venv's Python (Playwright + Chromium, hash-pinned in
tap_web/skills/drive-browser/requirements.txt), never by pytest: it needs the e2e stack up. Two journeys:

1. ``ada``, linked by the boot record, signs in at Keycloak and lands in TAP with a session: the page that
   comes back is TAP's, TAP has set its session cookie, and the home page, which is behind the login wall,
   renders instead of redirecting to the login page.
2. ``eve``, a real Keycloak user with no link, signs in at Keycloak and TAP refuses her with
   ``identity_not_linked``, with no TAP session.

The browser maps tap.e2e.test and keycloak.e2e.test to 127.0.0.1, where the lane publishes the edge (443) and
Keycloak (8444). It does not trust the lane's test CA (``ignore_https_errors``): the TLS hop under test is TAP's
server-side metadata fetch, which does trust it. Passwords arrive in the environment, made fresh by the driver.
Exit status 0 means both journeys held; anything else prints what was seen.
"""

from __future__ import annotations

import os
import sys
from typing import Any

TAP = "https://tap.e2e.test"
START = f"{TAP}/auth/saml/keycloak/login/?next=/"
PROTECTED = f"{TAP}/"


def _sign_in(browser: Any, username: str, password: str) -> tuple[Any, Any]:
    context = browser.new_context(ignore_https_errors=True)
    page = context.new_page()
    page.goto(START)
    # allauth's confirm page: one POST form that starts the SAML login (no sign-in on a GET, Q183 pending).
    page.locator("form[method=post] button[type=submit], form[method=post] input[type=submit]").first.click()
    page.wait_for_url("https://keycloak.e2e.test:8444/**")
    page.fill("#username", username)
    page.fill("#password", password)
    page.click("#kc-login")
    page.wait_for_url(f"{TAP}/**")
    page.wait_for_load_state("networkidle")
    return context, page


def main() -> int:
    from playwright.sync_api import sync_playwright

    failures: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            args=["--host-resolver-rules=MAP tap.e2e.test 127.0.0.1, MAP keycloak.e2e.test 127.0.0.1"]
        )
        context, page = _sign_in(browser, "ada", os.environ["SAML_E2E_ADA_PASSWORD"])
        cookies = {c["name"] for c in context.cookies(TAP)}
        page.goto(PROTECTED)
        page.wait_for_load_state("networkidle")
        # The cookie name carries the stack's label (``sessionid_<label>``) when TAP_SESSION_LABEL is set.
        if not any(name == "sessionid" or name.startswith("sessionid_") for name in cookies):
            failures.append(f"ada: no TAP session cookie after sign-in (cookies: {sorted(cookies)})")
        if "/auth/" in page.url:
            failures.append(f"ada: the login wall still sends her to {page.url}")
        else:
            print(f"ada: signed in, {PROTECTED} rendered at {page.url}")
        context.close()

        context, page = _sign_in(browser, "eve", os.environ["SAML_E2E_EVE_PASSWORD"])
        body = page.content()
        cookies = {c["name"] for c in context.cookies(TAP)}
        page.goto(PROTECTED)
        page.wait_for_load_state("networkidle")
        if "identity_not_linked" not in body and "not linked" not in body:
            failures.append(f"eve: expected the identity_not_linked refusal, got {page.url}")
        elif "/auth/" not in page.url:
            failures.append(f"eve: refused, yet {PROTECTED} rendered at {page.url} (a session exists)")
        else:
            print("eve: refused as not linked, and no TAP session")
        context.close()
        browser.close()
    for failure in failures:
        print(f"FAIL {failure}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
