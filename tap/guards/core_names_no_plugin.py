"""Core names no plugin — `req-tap-plugin-arch-core-names-no-plugin` (anti-pattern AP-18).

No core code, template, static file, setting, URL or schema names a plugin's slug, route, entity
type or page. A plugin's page is a Page in its own bundle; its links are declared in its own panel
config (`row_url_template`, `nav_rules`, `detail_page_slug`). Core that names a plugin carries a
dependency in the wrong direction: it breaks when the plugin is absent, renames or moves, and it
hides the plugin's contract in a file the plugin's maintainers never read. tap#2068 removed four
such sites that had survived for months behind a JS-only test with a frozen baseline.

What it scans, in every core root (each `tap_*` app plus the `tap` project package), production
files only (tests, fixtures and migrations are out of scope, as for every tree scanner):

- **Python string literals**, read with `ast`, so comments and docstrings are never scanned.
- **Templates** (`templates/**/*.html`), with `{# … #}`, `{% comment %}` and `<!-- -->` removed; quoted
  path literals and unquoted URL attributes (`<a href=/x>`) are both read.
- **Static JavaScript** (`static/**/*.js`), with comments removed by a scanner that reads strings,
  template literals and regex literals as code, so a `//` inside a string never hides the rest of its line.
- **JSON schemas and core GRIFT data** (`**/schemas/**/*.json`, `*.schema.json`, `data/*.json`):
  every string value and key, except the prose keys (`description`, `title`, `$comment`,
  `examples`).

What it flags, as `kind: literal @ file:line`:

- **slug** — a literal that IS a plugin slug, or starts `<slug>__` (an owner-namespaced entity
  type), for each plugin installed in the stack running the guard.
- **type** — a `<owner>__<name>` literal whose owner is neither a core app label nor a core fixture
  plugin. In Python only where the literal stands for an entity type (an argument, keyword,
  dict key or assignment named for a type, or a membership test against one); ORM lookups and
  flattened settings keys share the shape and are not types. In JSON, any such value or key. Not
  in templates or JS, where the same shape is the BEM spelling of CSS classes (`statcard__value`).
- **route** — an absolute path literal (`/x…`) whose first segment is not a core route. In Python
  only where the literal is used as a URL (a name, keyword or dict key containing url, href, slug,
  link, route, redirect or location, or the argument of a redirect), because Python also carries
  filesystem paths of the same shape. In JSON, any value.

How the guard learns plugin slugs without core recording any (`req-tap-plugin-arch-core-names-no-plugin-5`):
it asks the stack. `tap.plugin_testing.installed_plugin_slugs()` is the one reading of the installed
set, the same one `INSTALLED_APPS` uses; nothing in core lists a plugin to be found. In core CI only
core's fixture plugins are installed, so the **type** and **route** checks are the ones that bite
there: they need no slug knowledge, because the shape of an owner-namespaced type and the set of
core routes are both derived from core itself. The **slug** check bites where real plugins are
installed: a developer stack, and `product-health`, which runs `manage.py guards --only
core-names-no-plugin` inside each product's real composition after it boots.

Core fixture plugins are exempt: the plugins core's own CI profile (`boot/core_ci.boot.json`)
installs to test itself. They are read from that committed profile, not from a list here.

Core routes are derived, never listed: the reserved prefixes core apps declare
(`tap_web.reserved`), the top-level segments of the root URLconf (walking into its `""`
includes, but never the Page catch-all), the static URL; and, as exact paths that clear
themselves and nothing under them, the slugs of the Page records (and only Page records) core seeds
from its own GRIFT bundles, less any path an installed plugin seeds as its own Page (there the core
Page is the finding, so it cannot clear itself). A core literal at a path an installed plugin seeds as
its own Page is a finding before any of these allowances is consulted, so a plugin Page under a core
segment that is not a reserved Page prefix (`/panel/dashboard`) is not cleared by that segment. Each
source is itself held: the URLconf by
`tap_web/tests/test_core_names_no_plugin_route.py`, which pins `tap_web.urls` to its declared core
prefixes and every top-level segment of the root URLconf to core's declared ones (so a plugin prefix
added to any included urlconf fails there, rather than reading as core here); the bundles by this
guard's own JSON route check, so a core bundle cannot both add a plugin route and make it core; a
core Page's own exact path is checked against the installed plugins' Pages, and in a stack without
that plugin its claim to the path is held by review.

There is no baseline. A finding is fixed in the same change, or the change does not land.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from django.apps import AppConfig

from tap.guards.base import REPO_ROOT, Guard
from tap.source_scan import default_out_of_scope, is_excluded_dir, iter_parsed_sources

#: The profile core's CI boots to test itself. Its plugins are core's fixture plugins.
CORE_CI_PROFILE = REPO_ROOT / "boot" / "core_ci.boot.json"

#: `<owner>__<name>`: the shape of an owner-namespaced entity type.
_OWNED_TYPE = re.compile(r"^([a-z][a-z0-9_]*[a-z0-9])__([a-z][a-z0-9_]*)$")
_OWNED_TYPE_TOKEN = re.compile(r"(?<![A-Za-z0-9_])([a-z][a-z0-9_]*[a-z0-9])__([a-z][a-z0-9_]*)(?![A-Za-z0-9_])")
#: A template or interpolation part inside a path: `{{ … }}`, `{% … %}`, `${…}`.
_DYNAMIC_PART = re.compile(r"\{\{[^\n]*?\}\}|\{%[^\n]*?%\}|\$\{[^}\n]*\}")
#: A quoted absolute-path literal in JS or a template. Its first character is static; after it, a
#: template or interpolation part (`{{ … }}`, `{% … %}`, `${…}`) may hold spaces and quotes, so
#: `"/partner/{{ row.id }}/"` is read with its static first segment. A path whose FIRST segment is
#: dynamic (`"/{{ page.slug }}"`) never matches.
_QUOTED_PATH = re.compile(r"""(["'`])(/[A-Za-z0-9_.\-](?:""" + _DYNAMIC_PART.pattern + r"""|[^"'`\s])*)\1""")
#: An unquoted HTML attribute holding a path (`<a href=/x>`), which HTML allows and the quoted pattern misses.
_UNQUOTED_ATTR_PATH = re.compile(
    r"""(?<![\w-])(?:href|src|action|formaction|hx-(?:get|post|put|patch|delete)|data-[\w-]*url[\w-]*)"""
    r"""\s*=\s*(/[A-Za-z0-9_.\-][^\s"'<>`]*)""",
    re.IGNORECASE,
)
#: A Python name, keyword or key that says "this value is a URL".
_URLISH = re.compile(r"(url|href|slug|link|route|redirect|location)", re.IGNORECASE)
#: A Python name, keyword or key that says "this value is an entity type".
_TYPEISH = re.compile(r"type", re.IGNORECASE)
#: Calls whose first argument is a URL.
_REDIRECT_CALLS = frozenset({"redirect", "HttpResponseRedirect", "HttpResponsePermanentRedirect"})
#: Calls whose string arguments are ORM lookup paths (`entity__name`), which share the type shape.
_ORM_CALLS = frozenset(
    {
        "filter",
        "exclude",
        "get",
        "order_by",
        "values",
        "values_list",
        "select_related",
        "prefetch_related",
        "only",
        "defer",
        "annotate",
        "aggregate",
        "distinct",
        "F",
        "Q",
        "OuterRef",
        "Prefetch",
    }
)
#: JSON keys whose values are prose, not names (plugin names used as examples in prose are allowed).
_JSON_PROSE_KEYS = frozenset({"description", "title", "$comment", "examples", "note", "notes"})
#: JSON Schema keywords whose object's keys are property names, never annotations.
_SCHEMA_CONTAINERS = frozenset({"properties", "$defs", "definitions", "patternProperties"})


def fixture_slugs() -> frozenset[str]:
    """The plugins core's own CI profile installs: core's fixture plugins, exempt by definition."""
    record = json.loads(CORE_CI_PROFILE.read_text(encoding="utf-8"))
    return frozenset(p["slug"] for p in record.get("install", {}).get("plugins", []))


def plugin_slugs() -> frozenset[str]:
    """The non-fixture plugins installed in the stack running the guard. Core lists none."""
    from tap.plugin_testing import installed_plugin_slugs

    return frozenset(installed_plugin_slugs()) - fixture_slugs()


def _core_app_configs() -> list[AppConfig]:
    from django.apps import apps

    return [
        c
        for c in apps.get_app_configs()
        if c.name == "tap" or (c.name.startswith("tap_") and not c.name.startswith("tap_plugin."))
    ]


def core_owner_labels() -> frozenset[str]:
    """Owners a core-owned type may carry: every core app's label and package name, and `tap`."""
    labels = {"tap"}
    for config in _core_app_configs():
        labels.update({config.label, config.name.split(".")[0]})
    return frozenset(labels)


def _first_segment(route: str) -> str:
    return route.lstrip("/").split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]


def urlconf_segments(patterns: list[Any]) -> set[str]:
    """First literal segment of every pattern, walking into `""` includes; the Page catch-all names none.

    Regex patterns are read with their escapes removed (`^\\.well-known/` is `.well-known`).
    """
    from django.urls import URLResolver

    segments: set[str] = set()
    for pattern in patterns:
        text = re.sub(r"\\(.)", r"\1", str(pattern.pattern).lstrip("^"))
        if text.startswith("<"):  # the Page catch-all: every path, so it names none
            continue
        if text == "" and isinstance(pattern, URLResolver):
            segments |= urlconf_segments(pattern.url_patterns)
            continue
        segment = _first_segment(text)
        if segment:
            segments.add(segment)
    return segments


def core_route_segments() -> frozenset[str]:
    """First path segments core itself serves, derived from core's own declarations.

    Core's Page slugs are not among them: a Page is one exact path (`core_page_paths`), and letting its
    first segment in would let a core bundle seeding `/consumer/dashboard` clear `/consumer/<anything>`.
    """
    from django.conf import settings
    from django.urls import get_resolver

    from tap_web.reserved import normalize_prefix

    segments = {"admin"} | urlconf_segments(get_resolver().url_patterns)
    for config in _core_app_configs():
        for prefix in getattr(config, "reserved_url_prefixes", []) or []:
            segments.add(_first_segment(normalize_prefix(prefix)))
    segments.add(_first_segment("/" + settings.STATIC_URL))
    return frozenset(s for s in segments if s)


def core_page_paths(plugin_pages: frozenset[str] | None = None) -> frozenset[str]:
    """The exact paths of the Pages core seeds from its own bundles; each allows itself and nothing under it.

    A path an installed plugin seeds as its own Page is left out: a core Page there is the leak (a Page
    is keyed by its slug, so the two are one node), and letting it in would let it clear itself when
    its bundle is scanned. Without that plugin in the stack the claim is held by review.
    """
    if plugin_pages is None:
        plugin_pages = plugin_page_paths()
    paths: set[str] = set()
    for bundle in _core_bundle_paths():
        for value in page_slugs(json.loads(bundle.read_text(encoding="utf-8"))):
            if value.startswith("/"):
                paths.add(_page_path(value))
    return frozenset(paths) - plugin_pages


def plugin_page_paths(configs: list[Any] | None = None) -> frozenset[str]:
    """The exact paths of the Pages the installed non-fixture plugins seed from their own bundles.

    Read from each plugin's manifest (`[grift]`) in the stack running the guard; core lists none.
    """
    if configs is None:
        from tap_plugins.seeding import all_tap_plugins

        configs = all_tap_plugins()
    fixtures = fixture_slugs()
    paths: set[str] = set()
    for config in configs:
        manifest = config.manifest
        if manifest is None or manifest.slug in fixtures:
            continue
        for bundle in manifest.grift:
            document = json.loads((manifest.plugin_root / bundle.path).read_text(encoding="utf-8"))
            paths.update(_page_path(v) for v in page_slugs(document) if v.startswith("/"))
    return frozenset(paths)


def _page_path(value: str) -> str:
    """A path without its query or fragment and without a trailing slash: the form a Page slug is compared in."""
    return value.split("?", 1)[0].split("#", 1)[0].rstrip("/") or "/"


def _core_roots() -> list[Path]:
    roots = [REPO_ROOT / "tap"]
    roots += sorted(
        p for p in REPO_ROOT.iterdir() if p.is_dir() and p.name.startswith("tap_") and (p / "apps.py").exists()
    )
    return roots


def _in_scope(path: Path) -> bool:
    rel = path.relative_to(REPO_ROOT)
    return not (is_excluded_dir(rel) or default_out_of_scope(rel) or "fixtures" in rel.parts)


def _files(pattern: str) -> Iterator[Path]:
    for root in _core_roots():
        for path in sorted(root.rglob(pattern)):
            if path.is_file() and _in_scope(path):
                yield path


def _core_bundle_paths() -> list[Path]:
    return [p for p in _files("*.grift.json") if p.parent.name == "data"]


def page_slugs(node: object) -> Iterator[str]:
    """The `slug` of every Page record in a GRIFT document, and of nothing else.

    A GRIFT record is `{"entity": {"entity_type": ...}, "node": {...}}`. Only a record whose type is
    the Page model's own carries a route; a `slug` on a panel, a Search or a config is not one, and
    letting it in would let a core bundle declare a plugin prefix "core" by naming it anywhere.
    """
    from tap_web.models import Page

    if isinstance(node, dict):
        entity, record = node.get("entity"), node.get("node")
        if isinstance(entity, dict) and isinstance(record, dict) and entity.get("entity_type") == Page.ENTITY_TYPE:
            slug = record.get("slug")
            if isinstance(slug, str):
                yield slug
        for value in node.values():
            yield from page_slugs(value)
    elif isinstance(node, list):
        for item in node:
            yield from page_slugs(item)


class Classifier:
    """Decides whether one literal names a plugin. Built once per check from the derived sets."""

    def __init__(
        self,
        slugs: frozenset[str],
        owners: frozenset[str],
        routes: frozenset[str],
        pages: frozenset[str] = frozenset(),
        plugin_pages: frozenset[str] = frozenset(),
    ) -> None:
        self.slugs = slugs
        self.owners = owners
        self.routes = routes
        self.pages = pages  # exact core Page paths, never prefixes
        self.plugin_pages = plugin_pages  # exact paths installed plugins seed as their own Pages

    def slug(self, value: str) -> bool:
        return any(value == s or value.startswith(f"{s}__") for s in self.slugs)

    def foreign_type(self, value: str) -> bool:
        match = _OWNED_TYPE.match(value)
        return match is not None and match.group(1) not in self.owners

    def foreign_route(self, value: str) -> bool:
        """A path core does not serve, or one an installed plugin seeds as its own Page.

        Page ownership is decided first: a plugin may seed a Page under a core segment that is not a
        reserved Page prefix (`/panel/dashboard`), and no core prefix clears a core literal naming it.
        """
        if not value.startswith("/") or value.startswith("//"):
            return False
        segment = _first_segment(value)
        if not segment or any(ch in segment for ch in "{<$%"):
            return False  # the landing page, or a path built from a variable
        if _page_path(value) in self.plugin_pages:
            return True
        path = _DYNAMIC_PART.sub("", value.split("?", 1)[0])  # a `{{ row.id }}` dot is not a file extension
        last = path.rsplit("/", 1)[-1]  # empty when the path ends in "/", which names no file
        if "." in last and "?" not in value:
            return False  # a file (an icon, a script), not a route
        return segment not in self.routes and _page_path(value) not in self.pages

    def route_slug(self, value: str) -> bool:
        """A path whose first segment is a plugin slug, spelt with underscores or dashes."""
        return value.startswith("/") and _first_segment(value).replace("-", "_") in self.slugs

    def text_findings(self, text: str, rel: str, *, html: bool = False) -> Iterator[str]:
        """Findings in comment-stripped template or JS text; `html` also reads unquoted attribute values.

        The `<owner>__<name>` shape is not checked here: it is also the BEM spelling of CSS classes
        (`statcard__value`), which templates and JS carry by the hundred. The slug check covers
        those surfaces for installed plugins, and the route check needs no slug knowledge.
        """
        for match in _OWNED_TYPE_TOKEN.finditer(text):
            if self.slug(match.group(0)):
                yield f"slug: {match.group(0)} @ {rel}:{_line(text, match.start())}"
        paths = [(m.group(2), m.start()) for m in _QUOTED_PATH.finditer(text)]
        if html:
            paths += [(m.group(1), m.start()) for m in _UNQUOTED_ATTR_PATH.finditer(text)]
        for literal, offset in paths:
            if self.route_slug(literal):
                yield f"slug: {literal} @ {rel}:{_line(text, offset)}"
            elif self.foreign_route(literal):
                yield f"route: {literal} @ {rel}:{_line(text, offset)}"
        for slug in self.slugs:
            for match in re.finditer(rf"""(["'`]){re.escape(slug)}\1""", text):
                yield f"slug: {slug} @ {rel}:{_line(text, match.start())}"


def _line(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _blank(match: re.Match[str]) -> str:
    """Replace a stripped span with its newlines only, so line numbers after it stay true."""
    return "\n" * match.group(0).count("\n")


#: After one of these (or at the start), a `/` opens a regular-expression literal, not a division.
_REGEX_PRECEDERS = frozenset("(,=:[!&|?{};+-*%<>~^")
#: After one of these keywords, too: `return /[//]/.test(x)` is a regex, and reading its `//` as a
#: comment would hide the rest of the line.
_REGEX_KEYWORDS = frozenset(
    {
        "return",
        "typeof",
        "instanceof",
        "in",
        "of",
        "new",
        "delete",
        "void",
        "throw",
        "case",
        "do",
        "else",
        "yield",
        "await",
    }
)


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch in "_$"


def _skip_regex_literal(source: str, start: int) -> int:
    """Index just past the regex literal opening at `start` (its closing `/`, then its flags)."""
    i, in_class = start + 1, False
    while i < len(source) and source[i] != "\n":
        ch = source[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "[":
            in_class = True
        elif ch == "]":
            in_class = False
        elif ch == "/" and not in_class:
            i += 1
            while i < len(source) and source[i].isalpha():
                i += 1
            return i
        i += 1
    return i


def strip_js_comments(source: str) -> str:
    """Remove `//` and `/* */` comments, reading strings, template literals and regex literals as code.

    A `//` inside a string (`"See // notes"`) or a regex is not a comment, so the rest of its line
    (a live link, say) is kept. Each removed comment keeps its newlines, so line numbers stay true.
    """
    out: list[str] = []
    i, n = 0, len(source)
    previous = ""  # the last non-space code character, to tell a regex literal from a division
    word = ""  # the last code token when it was a word (`return`), else empty
    member = False  # that word followed `.` or `?.`: a property (`stats.return`), never a keyword
    while i < n:
        ch = source[i]
        if ch in "\"'`":
            j = i + 1
            while j < n and source[j] != ch:
                if source[j] == "\\":
                    j += 1
                elif source[j] == "\n" and ch != "`":
                    break  # an unterminated string ends at its line
                j += 1
            out.append(source[i : j + 1])
            i, previous, word = j + 1, ch, ""
        elif source.startswith("//", i):
            j = source.find("\n", i)
            i = n if j < 0 else j
        elif source.startswith("/*", i):
            j = source.find("*/", i + 2)
            end = n if j < 0 else j + 2
            out.append("\n" * source.count("\n", i, end))
            i = end
        elif ch == "/" and (previous == "" or previous in _REGEX_PRECEDERS or (word in _REGEX_KEYWORDS and not member)):
            j = _skip_regex_literal(source, i)
            out.append(source[i:j])
            i, previous, word = j, "/", ""
        else:
            out.append(ch)
            if _is_word_char(ch):
                continues = i > 0 and source[i - 1] == previous and _is_word_char(previous)
                if not continues:
                    member = previous == "."  # `a.return`, `a?.return`, `a. return`
                word = word + ch if continues else ch
            elif not ch.isspace():
                word = ""
            if not ch.isspace():
                previous = ch
            i += 1
    return "".join(out)


def strip_template_comments(source: str) -> str:
    source = re.sub(r"\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}", _blank, source, flags=re.S)
    source = re.sub(r"\{#.*?#\}", _blank, source, flags=re.S)
    return re.sub(r"<!--.*?-->", _blank, source, flags=re.S)


def _docstring_ids(tree: ast.Module) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                ids.add(id(first.value))
    return ids


def _call_name(call: ast.Call) -> str:
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _target_name(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
        return node.slice.value
    return ""


def _python_contexts(tree: ast.Module) -> tuple[dict[int, str], set[int]]:
    """Map each string constant to the name it is bound to (keyword, key, target, call), and the ORM-argument set.

    The name is what says whether a literal is a URL or a type; a literal with no such name is left
    to the slug check alone.
    """
    names: dict[int, str] = {}
    orm: set[int] = set()

    def bind(value: ast.AST, name: str) -> None:
        for sub in ast.walk(value):
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                names[id(sub)] = name  # ast.walk is outer-first, so the innermost binding wins

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if name in _ORM_CALLS:
                for arg in node.args:
                    orm.update(id(s) for s in ast.walk(arg))
            if name in _REDIRECT_CALLS and node.args:
                bind(node.args[0], "redirect")
            for kw in node.keywords:
                if kw.arg:
                    bind(kw.value, kw.arg)
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    bind(value, key.value)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if node.value is not None and (name := _target_name(target)):
                    bind(node.value, name)
        elif isinstance(node, ast.Compare):
            sides = [node.left, *node.comparators]
            label = next((n for n in (_target_name(s) for s in sides) if n), "")
            if label:
                for side in sides:
                    bind(side, label)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            signature = node.args
            positional = [*signature.posonlyargs, *signature.args]
            for parameter, default in zip(
                positional[len(positional) - len(signature.defaults) :], signature.defaults, strict=True
            ):
                bind(default, parameter.arg)
            for parameter, kw_default in zip(signature.kwonlyargs, signature.kw_defaults, strict=True):
                if kw_default is not None:
                    bind(kw_default, parameter.arg)
    return names, orm


def python_findings(classifier: Classifier, tree: ast.Module, rel: str) -> Iterator[str]:
    docstrings = _docstring_ids(tree)
    names, orm = _python_contexts(tree)
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)) or id(node) in docstrings:
            continue
        value, where = node.value, f"{rel}:{node.lineno}"
        name = names.get(id(node), "")
        if classifier.slug(value) or classifier.route_slug(value):
            yield f"slug: {value} @ {where}"
        elif id(node) not in orm and _TYPEISH.search(name) and classifier.foreign_type(value):
            yield f"type: {value} @ {where}"
        elif _URLISH.search(name) and classifier.foreign_route(value):
            yield f"route: {value} @ {where}"


def _json_findings(
    classifier: Classifier, node: object, rel: str, line_of: dict[str, int], *, names_properties: bool = False
) -> Iterator[str]:
    """Findings in a JSON document's keys and values.

    A prose key (`description`, `title`, …) is skipped only as an annotation: a value that is not an
    object, under a key that is not a property name. Under `properties`, `$defs`, `definitions` or
    `patternProperties` the keys name properties, so a property called `title` is read like any other.
    """
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _json_value_findings(classifier, key, rel, line_of)
            if key in _JSON_PROSE_KEYS and not names_properties and not isinstance(value, dict):
                continue
            yield from _json_findings(
                classifier, value, rel, line_of, names_properties=(not names_properties and key in _SCHEMA_CONTAINERS)
            )
    elif isinstance(node, list):
        for item in node:
            yield from _json_findings(classifier, item, rel, line_of)
    elif isinstance(node, str):
        yield from _json_value_findings(classifier, node, rel, line_of)


def _json_value_findings(classifier: Classifier, value: str, rel: str, line_of: dict[str, int]) -> Iterator[str]:
    where = f"{rel}:{line_of.get(value, 0)}"
    if classifier.slug(value) or classifier.route_slug(value):
        yield f"slug: {value} @ {where}"
    elif classifier.foreign_type(value):
        yield f"type: {value} @ {where}"
    elif classifier.foreign_route(value):
        yield f"route: {value} @ {where}"


def _first_lines(text: str) -> dict[str, int]:
    """Each quoted JSON string's first line, for reporting (JSON parsing keeps no positions)."""
    lines: dict[str, int] = {}
    for match in re.finditer(r'"((?:[^"\\]|\\.)*)"', text):
        lines.setdefault(match.group(1), _line(text, match.start()))
    return lines


def default_classifier() -> Classifier:
    """The classifier the guard runs with, built from the stack: the derived core sets and the installed plugins'."""
    plugin_pages = plugin_page_paths()
    return Classifier(
        plugin_slugs(),
        core_owner_labels() | fixture_slugs(),
        core_route_segments(),
        core_page_paths(plugin_pages),
        plugin_pages,
    )


def findings(classifier: Classifier | None = None) -> list[str]:
    """Every place core names a plugin, as `kind: literal @ file:line`, sorted."""
    classifier = classifier or default_classifier()
    found: set[str] = set()
    roots = _core_roots()
    for parsed in iter_parsed_sources(roots, skip=lambda p: default_out_of_scope(p) or "fixtures" in p.parts):
        found.update(python_findings(classifier, parsed.tree, parsed.path.relative_to(REPO_ROOT).as_posix()))
    for path in _files("*.html"):
        if "templates" in path.relative_to(REPO_ROOT).parts:
            text = strip_template_comments(path.read_text(encoding="utf-8"))
            found.update(classifier.text_findings(text, path.relative_to(REPO_ROOT).as_posix(), html=True))
    for path in _files("*.js"):
        if "static" in path.relative_to(REPO_ROOT).parts:
            text = strip_js_comments(path.read_text(encoding="utf-8"))
            found.update(classifier.text_findings(text, path.relative_to(REPO_ROOT).as_posix()))
    for path in _files("*.json"):
        parts = path.relative_to(REPO_ROOT).parts
        if "schemas" in parts or path.name.endswith(".schema.json") or path.parent.name == "data":
            text = path.read_text(encoding="utf-8")
            found.update(
                _json_findings(classifier, json.loads(text), path.relative_to(REPO_ROOT).as_posix(), _first_lines(text))
            )
    return sorted(found)


class CoreNamesNoPluginGuard(Guard):
    slug = "core-names-no-plugin"
    map_row = "Core names no plugin"
    rid = "req-tap-plugin-arch-core-names-no-plugin"
    description = (
        "Core once hardcoded plugin routes, a per-type plugin URL map, a plugin fallback route and a plugin "
        "batch link (tap#2068), kept alive by a JS-only test with a frozen baseline. This fails on any plugin "
        "slug, `<owner>__<type>` with a non-core owner, or non-core route literal in core Python, templates, "
        "static JS and JSON schemas (AP-18 in specs/spec-tap-antipatterns.md)."
    )

    def check(self) -> None:
        """Fail on any core literal that names a plugin.

        TAP-IMPLEMENTS: req-tap-plugin-arch-core-names-no-plugin@67f4e16fda6d/7f0fadb0d5b4 (enforcement) — the guard
            that fails a plugin's slug, type or route named in core.
        """
        found = findings()
        if found:
            raise AssertionError(
                f"Core names a plugin ({len(found)}):\n  "
                + "\n  ".join(found)
                + "\n\nA plugin's page is a Page in its own bundle and its links live in its own panel config "
                "(row_url_template, nav_rules, detail_page_slug). If a plugin needs core to know about it, core "
                "needs a generic mechanism, not the plugin's name (req-tap-plugin-arch-core-names-no-plugin, AP-18)."
            )
