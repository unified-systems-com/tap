"""The Content-Security-Policy every page response carries (req-tap-serving-csp).

Three kinds of check. The settings are read as declared. The header and the nonce are checked on real
responses through Django's own middleware. And the templates are scanned, because a script the policy
blocks fails silently in a browser: the only full pages allowed an inline script are listed here, each
must carry the nonce, and no other template may hold one. A panel arrives by htmx as its own response,
so a nonce in it could not match the page's; the graph code starts itself from a data attribute instead.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

import pytest
from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.middleware.csp import ContentSecurityPolicyMiddleware
from django.template import engines
from django.template.response import TemplateResponse
from django.test import Client, RequestFactory
from django.utils.csp import CSP

REPO = Path(__file__).resolve().parents[2]
HEADER = "Content-Security-Policy"
CSP_MIDDLEWARE = "django.middleware.csp.ContentSecurityPolicyMiddleware"

#: The whole policy, as text, with the nonce's place marked. One statement of it for the tests to hold.
EXPECTED_DIRECTIVES = {
    "default-src": "'self'",
    "script-src": "'self' 'nonce-{nonce}'",
    "style-src": "'self' 'unsafe-inline'",
    "img-src": "'self' data: blob:",
    "font-src": "'self'",
    "connect-src": "'self'",
    "object-src": "'none'",
    "base-uri": "'self'",
    "frame-ancestors": "'none'",
}

#: The full pages that carry an inline script, each with the request's nonce. Nothing else may hold one.
PAGES_WITH_A_NONCED_SCRIPT = {
    "tap_grid/templates/admin/tap_grid/registryproxy/change_list.html",
    "tap_grid/templates/admin/tap_grid/registryproxy/registry_detail.html",
    "tap_web/templates/tap_web/auth/device_login.html",
    "tap_web/templates/tap_web/auth/enroll.html",
    "tap_web/templates/tap_web/auth/passkey_login.html",
}

_SKIPPED_DIRS = {".git", ".venv", "node_modules", "_dev-plugins", "tests", "logs"}
_SCRIPT_TAG = re.compile(r"<script\b([^>]*)>", re.IGNORECASE)
_DATA_TYPE = re.compile(r"""type\s*=\s*["']application/(?:ld\+)?json["']""", re.IGNORECASE)
_NONCE_ATTR = 'nonce="{{ csp_nonce }}"'


def _core_templates() -> list[Path]:
    found = []
    for path in sorted(REPO.rglob("*.html")):
        parts = path.relative_to(REPO).parts
        if "templates" in parts and not _SKIPPED_DIRS.intersection(parts):
            found.append(path)
    return found


def _inline_script_tags(text: str) -> list[str]:
    """The attributes of each script tag that the browser would run from the page itself."""
    return [
        attrs
        for attrs in _SCRIPT_TAG.findall(text)
        if not re.search(r"(?<![\w-])src\s*=", attrs, re.IGNORECASE) and not _DATA_TYPE.search(attrs)
    ]


def _directives(header: str) -> dict[str, str]:
    return {name: value for name, _, value in (part.strip().partition(" ") for part in header.split(";"))}


@pytest.mark.spec("req-tap-serving-csp-1")
def test_the_policy_is_declared_enforced_and_whole() -> None:
    assert settings.SECURE_CSP == {
        "default-src": [CSP.SELF],
        "script-src": [CSP.SELF, CSP.NONCE],
        "style-src": [CSP.SELF, CSP.UNSAFE_INLINE],
        "img-src": [CSP.SELF, "data:", "blob:"],
        "font-src": [CSP.SELF],
        "connect-src": [CSP.SELF],
        "object-src": [CSP.NONE],
        "base-uri": [CSP.SELF],
        "frame-ancestors": [CSP.NONE],
    }
    # Enforced only: no report-only twin that could be mistaken for the policy.
    assert not settings.SECURE_CSP_REPORT_ONLY


@pytest.mark.spec("req-tap-serving-csp-1")
def test_script_src_allows_no_inline_no_eval_and_no_other_host() -> None:
    script_src = cast(list[str], cast(dict[str, Any], settings.SECURE_CSP)["script-src"])
    assert CSP.UNSAFE_INLINE not in script_src
    assert CSP.UNSAFE_EVAL not in script_src
    assert not [value for value in script_src if value not in (CSP.SELF, CSP.NONCE)]


@pytest.mark.spec("req-tap-serving-csp-2")
def test_the_middleware_sits_after_static_and_before_the_page_machinery() -> None:
    order = list(settings.MIDDLEWARE)
    assert order.count(CSP_MIDDLEWARE) == 1
    at = order.index(CSP_MIDDLEWARE)
    assert order.index("whitenoise.middleware.WhiteNoiseMiddleware") < at
    for later in (
        "django.contrib.sessions.middleware.SessionMiddleware",
        "django.middleware.csrf.CsrfViewMiddleware",
        "tap_auth.middleware.TapLoginRequiredMiddleware",
    ):
        assert at < order.index(later), later


@pytest.mark.spec("req-tap-serving-csp-2")
def test_the_policy_is_not_derived_from_debug() -> None:
    source = (REPO / "tap" / "settings.py").read_text(encoding="utf-8")
    start = source.index("SECURE_CSP = {")
    block = source[start : source.index("\n}\n", start)]
    assert "DEBUG" not in block and "_env" not in block and "os.environ" not in block


@pytest.mark.django_db
@pytest.mark.spec("req-tap-serving-csp-2")
def test_a_page_request_answers_with_the_policy() -> None:
    """The landing page redirects an anonymous visitor to sign-in; both responses carry the header."""
    redirect = Client().get("/", follow=False)
    assert redirect.status_code in {301, 302}, "an anonymous request for the landing page was expected to redirect"
    assert _directives(redirect.headers[HEADER])["default-src"] == EXPECTED_DIRECTIVES["default-src"]
    assert "Content-Security-Policy-Report-Only" not in redirect.headers
    response = Client().get("/", follow=True)
    hops = [first for first, _status in response.redirect_chain]
    assert hops, "an anonymous request for the landing page was expected to redirect to sign-in"
    assert HEADER in response.headers
    got = _directives(response.headers[HEADER])
    assert set(got) == set(EXPECTED_DIRECTIVES)
    for name, value in EXPECTED_DIRECTIVES.items():
        if name != "script-src":
            assert got[name] == value, name
    assert got["script-src"].startswith("'self'")
    assert "unsafe" not in got["script-src"]
    assert "Content-Security-Policy-Report-Only" not in response.headers


def _through_the_middleware(template_text: str) -> tuple[HttpResponse, str]:
    """Render `template_text` with the configured engine inside Django's CSP middleware."""

    def view(request: HttpRequest) -> HttpResponse:
        # A template response, so the engine (autoescaping on) is what writes the body.
        return TemplateResponse(request, engines["django"].from_string(template_text)).render()

    response = ContentSecurityPolicyMiddleware(view)(RequestFactory().get("/"))
    assert isinstance(response, HttpResponse)
    return response, response.content.decode()


@pytest.mark.spec("req-tap-serving-csp-3")
def test_a_template_nonce_is_the_nonce_in_the_header() -> None:
    response, body = _through_the_middleware('<script nonce="{{ csp_nonce }}">1</script>')
    rendered = re.fullmatch(r'<script nonce="([A-Za-z0-9_-]{16,})">1</script>', body)
    assert rendered is not None, body
    got = _directives(response.headers[HEADER])
    assert got["script-src"] == EXPECTED_DIRECTIVES["script-src"].format(nonce=rendered.group(1))


@pytest.mark.spec("req-tap-serving-csp-3")
def test_each_response_gets_its_own_nonce() -> None:
    template = "{{ csp_nonce }}"
    first = _through_the_middleware(template)[1]
    second = _through_the_middleware(template)[1]
    assert first and second and first != second


@pytest.mark.spec("req-tap-serving-csp-3")
def test_a_response_that_uses_no_nonce_allows_no_inline_script_at_all() -> None:
    response, _body = _through_the_middleware("<p>no script</p>")
    assert _directives(response.headers[HEADER])["script-src"] == "'self'"


@pytest.mark.spec("req-tap-serving-csp-3")
def test_the_context_processor_is_configured() -> None:
    processors = cast(dict[str, Any], settings.TEMPLATES[0]["OPTIONS"])["context_processors"]
    assert "django.template.context_processors.csp" in processors


@pytest.mark.spec("req-tap-serving-csp-3")
@pytest.mark.parametrize("relative", sorted(PAGES_WITH_A_NONCED_SCRIPT))
def test_each_listed_page_carries_the_nonce_on_its_script(relative: str) -> None:
    tags = _inline_script_tags((REPO / relative).read_text(encoding="utf-8"))
    assert len(tags) == 1, f"{relative}: expected exactly one inline script, found {len(tags)}"
    assert _NONCE_ATTR in tags[0], f"{relative}: its inline script has no {_NONCE_ATTR}"


@pytest.mark.spec("req-tap-serving-csp-4")
def test_no_other_core_template_holds_an_inline_script() -> None:
    """A new inline script fails here: a panel must not have one, and a full page joins the list above."""
    templates = _core_templates()
    assert len(templates) > 20, "the scan found too few templates, so it is reading the wrong tree"
    holders = {
        str(path.relative_to(REPO))
        for path in templates
        if _inline_script_tags(path.read_text(encoding="utf-8", errors="replace"))
    }
    assert holders == PAGES_WITH_A_NONCED_SCRIPT


#: An inline event handler (quoted or not), hx-on, or a javascript: link (quoted or not).
_BLOCKED_IN_A_TEMPLATE = re.compile(
    r"""\son[a-z]+\s*=|\bhx-on\b|\bhx-on:|href\s*=\s*["']?\s*javascript:""", re.IGNORECASE
)


@pytest.mark.spec("req-tap-serving-csp-4")
def test_the_template_scans_see_the_forms_the_policy_blocks() -> None:
    """The scans below are only worth their pass if they flag these."""
    for line in (
        '<a onclick="go()">',
        "<a onclick=go()>",
        "<body onload = start()>",
        '<div hx-on:click="go()">',
        '<a href="javascript:void(0)">',
        "<a href=javascript:history.back()>",
    ):
        assert _BLOCKED_IN_A_TEMPLATE.search(line), line
    for line in ('<a href="/on-call/">', "<p>turned on: yes</p>", '<script src="/static/x.js">'):
        assert not _BLOCKED_IN_A_TEMPLATE.search(line), line
    assert _inline_script_tags('<script data-src="/static/x.js">run()</script>') == [' data-src="/static/x.js"']
    assert _inline_script_tags("<script>run()</script>") == [""]
    assert _inline_script_tags('<script src="/static/x.js"></script>') == []
    assert _inline_script_tags("<script defer src=/static/x.js></script>") == []
    assert _inline_script_tags('<script type="application/json">{}</script>') == []


@pytest.mark.spec("req-tap-serving-csp-4")
def test_no_core_template_uses_what_the_policy_blocks() -> None:
    """Inline event handlers, hx-on and javascript: links are script the policy refuses without a word."""
    wrong = []
    for path in _core_templates():
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if _BLOCKED_IN_A_TEMPLATE.search(line):
                wrong.append(f"{path.relative_to(REPO)}:{number}")
    assert not wrong, wrong


@pytest.mark.spec("req-tap-serving-csp-4")
def test_graphs_start_from_a_data_attribute_not_an_inline_script() -> None:
    panel = (REPO / "tap_viz/templates/tap_viz/panels/graph_panel.html").read_text(encoding="utf-8")
    context = (REPO / "tap_viz/templates/tap_viz/graph_context.html").read_text(encoding="utf-8")
    assert 'data-tap-graph="{{ panel.entity_id }}"' in panel
    assert 'data-tap-graph="{{ graph_context_id }}"' in context
    script = (REPO / "tap_viz/static/tap_viz/js/panel-graph.js").read_text(encoding="utf-8")
    start = script[script.index("function startGraphsIn(root)") :]
    assert 'querySelectorAll("[data-tap-graph]")' in start
    assert "initGraph(container.dataset.tapGraph)" in start
    # Once per container, on page load, and for what htmx adds later.
    assert 'container.dataset.tapGraphStarted === "true"' in start
    assert '"DOMContentLoaded"' in start
    assert 'document.addEventListener("htmx:load"' in start


@pytest.mark.spec("req-tap-serving-csp-4")
def test_htmx_is_not_told_to_stamp_the_nonce_on_swapped_scripts() -> None:
    """That setting would hand the page's nonce to any script in any swapped fragment."""
    for path in [*_core_templates(), *sorted((REPO / "tap_web" / "static" / "tap_web" / "js").glob("*.js"))]:
        assert "inlineScriptNonce" not in path.read_text(encoding="utf-8", errors="replace"), path


@pytest.mark.spec("req-tap-serving-csp-5")
def test_the_api_docs_page_is_served_from_our_own_static_files() -> None:
    """With django-ninja installed as an app its docs page is the packaged one, not the CDN one."""
    assert "ninja" in settings.INSTALLED_APPS
    from django.template.loader import get_template

    packaged = str(cast(Any, get_template("ninja/swagger.html")).template.source)
    assert "://" not in packaged, "django-ninja's packaged docs page now names an outside host"
    assert not _inline_script_tags(packaged), "django-ninja's packaged docs page now holds an inline script"


@pytest.mark.spec("req-tap-serving-csp-4")
def test_back_links_go_back_from_a_static_file() -> None:
    """The two Back links were javascript: links; they are marked now and one static listener serves them."""
    for relative in ("tap_web/templates/tap_web/editor.html", "tap_web/templates/tap_web/panel_edit.html"):
        assert '<a href="/" data-tap-back ' in (REPO / relative).read_text(encoding="utf-8"), relative
    base = (REPO / "tap_web/templates/tap_web/base.html").read_text(encoding="utf-8")
    assert "tap_web/js/back-link.js" in base
    listener = (REPO / "tap_web/static/tap_web/js/back-link.js").read_text(encoding="utf-8")
    assert 'closest("[data-tap-back]")' in listener and "window.history.back()" in listener
