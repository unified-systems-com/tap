"""The core-names-no-plugin guard (AP-18): what it flags, what it leaves alone, where its sets come from.

The guard itself runs over the real tree in `tap/tests/test_guards.py`. These tests hold its
classifier to the cases that matter: the four sites tap#2068 removed, in the shapes they had, are
flagged; prose, comments, docstrings, ORM lookups, CSS classes, files and core's own routes are not.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tap.guards import core_names_no_plugin as guard
from tap.guards.base import REPO_ROOT

CORE_ROUTES = frozenset({"panel", "object", "api", "static", "auth", "__entity-viewer"})
OWNERS = frozenset({"tap", "tap_grid", "tap_web", "grid_fixtures"})


def _classifier(slugs: frozenset[str] = frozenset()) -> guard.Classifier:
    return guard.Classifier(slugs, OWNERS, CORE_ROUTES)


def _py(source: str, slugs: frozenset[str] = frozenset()) -> list[str]:
    return sorted(guard.python_findings(_classifier(slugs), ast.parse(source), "x.py"))


def _js(source: str, slugs: frozenset[str] = frozenset()) -> list[str]:
    return sorted(_classifier(slugs).text_findings(guard.strip_js_comments(source), "x.js"))


def _html(source: str, slugs: frozenset[str] = frozenset()) -> list[str]:
    return sorted(_classifier(slugs).text_findings(guard.strip_template_comments(source), "x.html", html=True))


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-2")
def test_python_route_bound_as_a_url_is_flagged() -> None:
    source = (
        "def build(panel):\n"
        '    detail_page_slug = "/administrivia/batch"\n'
        '    return {"_url": "/other-plugin/page?x=1"}\n'
        "def go():\n"
        '    return redirect("/third/plugin")\n'
    )
    assert _py(source) == [
        "route: /administrivia/batch @ x.py:2",
        "route: /other-plugin/page?x=1 @ x.py:3",
        "route: /third/plugin @ x.py:5",
    ]


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-2")
def test_python_core_routes_files_and_filesystem_paths_pass() -> None:
    source = (
        'url = "/object/x/y/"\n'
        'href = "/static/tap_web/icon.svg"\n'
        'root = "/app/.venv"\n'  # a filesystem path, not bound as a URL
        'landing_url = "/"\n'
        'page_url = "/{slug}"\n'
    )
    assert _py(source) == []


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-1")
def test_python_foreign_type_in_a_type_position_is_flagged() -> None:
    source = (
        'if node.entity_type == "fedramp_20x_ksi__finding":\n'
        "    pass\n"
        'q = Search(entity_type="aws_core__instance")\n'
        'DETAIL_TYPES = {"compliance_core__artifact"}\n'
    )
    assert _py(source) == [
        "type: aws_core__instance @ x.py:3",
        "type: compliance_core__artifact @ x.py:4",
        "type: fedramp_20x_ksi__finding @ x.py:1",
    ]


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-1")
def test_python_orm_lookups_settings_keys_and_core_types_pass() -> None:
    source = (
        'rows = Batch.objects.filter(entity__name="x").order_by("entity__created_at")\n'
        'search_fields = ["entity__name"]\n'
        'KEY = "branding__name"\n'
        'entity_type = "tap_grid__dimension"\n'
        'fixture_type = "grid_fixtures__node"\n'
    )
    assert _py(source) == []


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-4")
def test_python_docstrings_and_comments_are_prose() -> None:
    source = (
        '"""Example: a plugin such as samsite links /samsite/finding (fedramp_20x_ksi__finding)."""\n'
        '# detail_page_slug = "/samsite/finding"\n'
        "def f():\n"
        '    """detail_page_slug="/samsite/finding"."""\n'
    )
    assert _py(source, frozenset({"samsite"})) == []


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-1")
def test_installed_plugin_slug_is_flagged_anywhere_in_python() -> None:
    source = 'PLUGIN = "samsite"\nTYPE = "samsite__finding"\nmsg = "see the samsite page"\nPATH = "/samsite/x"\n'
    assert _py(source, frozenset({"samsite"})) == [
        "slug: /samsite/x @ x.py:4",
        "slug: samsite @ x.py:1",
        "slug: samsite__finding @ x.py:2",
    ]


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-2")
def test_js_shapes_removed_by_tap_2068_are_flagged() -> None:
    source = (
        "var PER_TYPE_DETAIL_URL = {\n"
        '  vdr_finding: function (id) { return "/samsite/finding/" + id; },\n'
        '  batch: function (id) { return "/administrivia/batch?batch_entity_id=" + id; },\n'
        "};\n"
        "href = `/fedramp-ksi/finding?entity_id=${id}`;\n"
    )
    assert _js(source) == [
        "route: /administrivia/batch?batch_entity_id= @ x.js:3",
        "route: /fedramp-ksi/finding?entity_id=${id} @ x.js:5",
        "route: /samsite/finding/ @ x.js:2",
    ]


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-4")
def test_js_comments_css_classes_core_routes_and_files_pass() -> None:
    source = (
        "// window.location = '/samsite/finding/';\n"
        "/* '/administrivia/batch'\n   spans lines */\n"
        'el.className = "statcard__value";\n'
        'window.location.href = "/object/" + t + "/" + id + "/";\n'
        'img.src = "/static/tap_web/x.svg";\n'
        'var protocolRelative = "//cdn.example";\n'
    )
    assert _js(source) == []


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-1")
def test_js_installed_slug_is_flagged() -> None:
    assert _js('var t = "samsite__finding"; var p = "samsite";', frozenset({"samsite"})) == [
        "slug: samsite @ x.js:1",
        "slug: samsite__finding @ x.js:1",
    ]


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-2")
def test_template_route_is_flagged_and_template_comments_are_prose() -> None:
    source = (
        '{# <a href="/samsite/finding"> #}\n'
        "<!-- <a href='/samsite/finding'> -->\n"
        '{% comment %}<a href="/samsite/x">{% endcomment %}\n'
        '<a href="/administrivia/batch">batches</a>\n'
        '<a href="/panel/{{ panel.url_id }}/">p</a>\n'
        '<div class="card__head"></div>\n'
    )
    assert _html(source) == ["route: /administrivia/batch @ x.html:4"]


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-1")
def test_json_schema_names_foreign_type_outside_prose() -> None:
    schema = {
        "description": "e.g. fedramp_20x_ksi__finding",
        "examples": ["aws_core__instance"],
        "properties": {"entity_type": {"enum": ["tap_grid__dimension", "aws_core__instance"]}},
    }
    found = sorted(guard._json_findings(_classifier(), schema, "x.json", {}))
    assert found == ["type: aws_core__instance @ x.json:0"]


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-4")
def test_fixture_plugins_are_read_from_core_ci_profile() -> None:
    record = json.loads((REPO_ROOT / "boot" / "core_ci.boot.json").read_text(encoding="utf-8"))
    assert guard.fixture_slugs() == {p["slug"] for p in record["install"]["plugins"]}


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-5")
def test_plugin_slugs_come_from_the_stack_and_exclude_fixtures() -> None:
    from tap.plugin_testing import installed_plugin_slugs

    assert guard.plugin_slugs() == set(installed_plugin_slugs()) - guard.fixture_slugs()


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-2")
def test_core_routes_are_derived_from_core() -> None:
    routes = guard.core_route_segments()
    assert {"panel", "object", "api", "auth", "files", "viz", "static", "admin"} <= routes
    assert "/__entity-viewer" in guard.core_page_paths()
    assert not any(r.startswith("<") for r in routes), "the Page catch-all must not count as a core route"


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-1", "req-tap-plugin-arch-core-names-no-plugin-2")
def test_core_names_no_plugin_today() -> None:
    assert guard.findings() == []


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-2")
def test_only_page_records_lend_their_slug_to_core_routes() -> None:
    """A `slug` on a panel or in a config is not a route; only a Page record's slug is (review round 1)."""
    bundle = {
        "nodes": [
            {"entity": {"entity_type": "page"}, "node": {"slug": "/__core-page"}},
            {"entity": {"entity_type": "panel"}, "node": {"slug": "/consumer/page", "config": {"slug": "/other/x"}}},
        ]
    }
    assert list(guard.page_slugs(bundle)) == ["/__core-page"]


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-2")
def test_json_route_values_are_flagged() -> None:
    """A core bundle or schema naming a plugin route is a finding, so it cannot add one and call it core."""
    bundle = {
        "description": "/consumer/page in prose is fine",
        "nodes": [{"node": {"config": {"row_url_template": "/consumer/page?id={entity_id}", "home": "/object/x/"}}}],
    }
    found = sorted(guard._json_findings(_classifier(), bundle, "x.json", {}))
    assert found == ["route: /consumer/page?id={entity_id} @ x.json:0"]


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-2")
def test_template_unquoted_attribute_route_is_flagged() -> None:
    source = "<a href=/consumer/page>x</a>\n<form action=/object/x/></form>\n<a class=card__head href=/panel/p/>p</a>\n"
    assert _html(source) == ["route: /consumer/page @ x.html:1"]


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-2")
def test_js_double_slash_inside_a_string_is_not_a_comment() -> None:
    source = (
        'const label = "See // notes"; location.href = "/consumer/page";\n'
        "const proto = 'http://x'; const next = '/consumer/next';\n"
        'var re = /a\\/\\/b/; window.location = "/consumer/after-regex";\n'
        "var t = `// not a comment ${x}`; go('/consumer/tpl'); // '/consumer/commented'\n"
    )
    assert _js(source) == [
        "route: /consumer/after-regex @ x.js:3",
        "route: /consumer/next @ x.js:2",
        "route: /consumer/page @ x.js:1",
        "route: /consumer/tpl @ x.js:4",
    ]


def test_js_comment_stripping_keeps_line_numbers() -> None:
    stripped = guard.strip_js_comments("a(); /* one\ntwo */ b(); // c\nd();\n")
    assert stripped.count("\n") == 3
    assert "one" not in stripped and "c\n" not in stripped


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-2")
def test_a_trailing_slash_names_no_file() -> None:
    """`/x/report.v2/` is a route, not a file: only a path that ends in a dotted name is exempt (review round 2)."""
    assert _js('location.href = "/partner/report.v2/";') == ["route: /partner/report.v2/ @ x.js:1"]
    assert _js('img.src = "/partner/report.v2";') == []


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-2")
def test_a_static_first_segment_before_a_template_part_is_checked() -> None:
    """A path whose dynamic part begins after its first segment is read; a dynamic first segment is not."""
    source = (
        '<a href="/partner/{{ row.id }}/">r</a>\n'
        '<a href="/partner/{% url "x" pk=row.id %}">u</a>\n'
        '<a href="/panel/{{ panel.url_id }}/">p</a>\n'
        '<a href="/{{ page.slug }}/">s</a>\n'
    )
    assert _html(source) == [
        'route: /partner/{% url "x" pk=row.id %} @ x.html:2',
        "route: /partner/{{ row.id }}/ @ x.html:1",
    ]
    assert _js("go(`/partner/${ row.id }/view`);") == ["route: /partner/${ row.id }/view @ x.js:1"]


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-2")
def test_a_core_page_clears_its_exact_path_not_its_first_segment() -> None:
    """A core bundle's Page at `/consumer/dashboard` must not clear `/consumer/<anything>` (review round 3)."""
    classifier = guard.Classifier(frozenset(), OWNERS, CORE_ROUTES, frozenset({"/consumer/dashboard"}))
    source = 'a = "/consumer/dashboard"; b = "/consumer/dashboard/?x=1"; c = "/consumer/other-page";\n'
    assert sorted(classifier.text_findings(guard.strip_js_comments(source), "x.js")) == [
        "route: /consumer/other-page @ x.js:1"
    ]


def test_core_page_slugs_do_not_widen_core_route_segments() -> None:
    assert "__entity-viewer" not in guard.core_route_segments()


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-1")
def test_a_schema_property_named_like_prose_is_read() -> None:
    """`title` under `properties` is a property, not an annotation; only annotation values are skipped."""
    schema = {
        "title": "consumer__record in a title is prose",
        "properties": {"title": {"enum": ["consumer__record"]}, "description": {"const": "/consumer/page"}},
        "$defs": {"note": {"default": "other__thing"}},
    }
    found = sorted(guard._json_findings(_classifier(), schema, "x.json", {}))
    assert found == [
        "route: /consumer/page @ x.json:0",
        "type: consumer__record @ x.json:0",
        "type: other__thing @ x.json:0",
    ]


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-2")
def test_a_regex_literal_after_return_does_not_hide_the_rest_of_its_line() -> None:
    """`return /[//]/` is a regex; reading its `//` as a comment hid the route after it (review round 4)."""
    source = (
        'function f(x) { return /[//]/.test(x) ? "/consumer/page" : "/object/"; }\n'
        'function g(x) { if (typeof /a\\/\\//.source) { go("/consumer/typeof"); } }\n'
        "var q = a / b; var r = c / d; go('/consumer/after-division');\n"
    )
    assert _js(source) == [
        "route: /consumer/after-division @ x.js:3",
        "route: /consumer/page @ x.js:1",
        "route: /consumer/typeof @ x.js:2",
    ]


def _plugin_config(tmp_path: Path, slug: str, pages: list[str]) -> SimpleNamespace:
    """A stand-in for an installed plugin's TapPluginConfig: its manifest and one seed bundle."""
    root = tmp_path / slug
    (root / "data").mkdir(parents=True)
    nodes = [{"entity": {"entity_type": "page"}, "node": {"slug": p}} for p in pages]
    nodes.append({"entity": {"entity_type": "panel"}, "node": {"slug": f"/{slug}/not-a-page"}})
    (root / "data" / "seed.grift.json").write_text(json.dumps({"nodes": nodes}), encoding="utf-8")
    manifest = SimpleNamespace(slug=slug, plugin_root=root, grift=[SimpleNamespace(path="data/seed.grift.json")])
    return SimpleNamespace(manifest=manifest)


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-2")
def test_plugin_page_paths_come_from_installed_plugins_bundles(tmp_path: Path) -> None:
    """Only Page records of non-fixture installed plugins, in the exact-path form (review round 4)."""
    fixture = sorted(guard.fixture_slugs())[0]
    configs = [
        _plugin_config(tmp_path, "consumer", ["/consumer/dashboard/", "/consumer/x?y=1"]),
        _plugin_config(tmp_path, fixture, ["/fixture/page"]),
        SimpleNamespace(manifest=None),
    ]
    assert guard.plugin_page_paths(configs) == {"/consumer/dashboard", "/consumer/x"}


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-2")
def test_a_core_page_at_an_installed_plugins_page_path_does_not_clear_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A core bundle seeding a Page at a plugin's own path is the finding, not its clearance (review round 4)."""
    bundle_path = tmp_path / "data" / "core.grift.json"
    bundle_path.parent.mkdir()
    bundle = {
        "nodes": [
            {"entity": {"entity_type": "page"}, "node": {"slug": "/consumer/dashboard"}},
            {"entity": {"entity_type": "page"}, "node": {"slug": "/__core-page"}},
        ]
    }
    bundle_path.write_text(json.dumps(bundle), encoding="utf-8")
    monkeypatch.setattr(guard, "_core_bundle_paths", lambda: [bundle_path])
    monkeypatch.setattr(guard, "plugin_page_paths", lambda configs=None: frozenset({"/consumer/dashboard"}))

    pages = guard.core_page_paths()
    assert pages == {"/__core-page"}
    classifier = guard.Classifier(frozenset(), OWNERS, CORE_ROUTES, pages)
    assert sorted(guard._json_findings(classifier, bundle, "x.json", {})) == ["route: /consumer/dashboard @ x.json:0"]


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-2")
def test_a_plugin_page_under_a_core_segment_is_not_cleared_by_that_segment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`panel` is a core segment but not a reserved Page prefix: a plugin's `/panel/dashboard` Page,
    seeded by core too, is a finding; Page ownership is checked before the prefix allowance (review round 5).
    """
    bundle_path = tmp_path / "data" / "core.grift.json"
    bundle_path.parent.mkdir()
    bundle = {"nodes": [{"entity": {"entity_type": "page"}, "node": {"slug": "/panel/dashboard"}}]}
    bundle_path.write_text(json.dumps(bundle), encoding="utf-8")
    monkeypatch.setattr(guard, "_core_bundle_paths", lambda: [bundle_path])
    monkeypatch.setattr(guard, "plugin_page_paths", lambda configs=None: frozenset({"/panel/dashboard"}))
    monkeypatch.setattr(guard, "plugin_slugs", lambda: frozenset())
    monkeypatch.setattr(guard, "core_owner_labels", lambda: OWNERS)
    monkeypatch.setattr(guard, "core_route_segments", lambda: CORE_ROUTES)

    classifier = guard.default_classifier()
    assert sorted(guard._json_findings(classifier, bundle, "x.json", {})) == ["route: /panel/dashboard @ x.json:0"]
    source = 'go("/panel/dashboard/"); go("/panel/other");\n'
    assert sorted(classifier.text_findings(guard.strip_js_comments(source), "x.js")) == [
        "route: /panel/dashboard/ @ x.js:1"
    ]


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-4")
def test_a_property_named_like_a_keyword_is_not_a_keyword() -> None:
    """`stats.return / total` is a division; the comment after it is prose and hides nothing (review round 5)."""
    source = (
        'const ratio = stats.return / total; // old route: "/consumer/page"\n'
        "const share = row?.in / all; // '/consumer/other'\n"
        'var d = obj. typeof / 2; // "/consumer/third"\n'
    )
    assert _js(source) == []
    assert _js('function f(x) { return /[//]/.test(x) ? "/consumer/page" : ""; }') == ["route: /consumer/page @ x.js:1"]


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-1")
def test_product_health_guard_reads_the_harness_checkout_at_app() -> None:
    """The guard step reads core from the harness checkout, not the published image (review round 5).

    docker-compose.yml bind-mounts the checkout over the image's /app, and product-health sets no
    COMPOSE_FILE that could replace that file, so `cd /app` in the step is the checkout at `harness_ref`.
    """
    import yaml

    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert ".:/app" in compose["services"]["web"]["volumes"]
    workflow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "product-health.yml").read_text(encoding="utf-8"))
    job = workflow["jobs"]["boot-and-check"]
    envs = [workflow.get("env") or {}, job.get("env") or {}, *((s.get("env") or {}) for s in job["steps"])]
    assert not any("COMPOSE_FILE" in env for env in envs)
    assert not any("COMPOSE_FILE" in str(s.get("run", "")) for s in job["steps"])
    checkout = job["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@") and "path" not in checkout["with"]
    assert checkout["with"]["ref"] == "${{ inputs.harness_ref }}"


def test_the_guard_is_on_the_guard_manifest_floor() -> None:
    """guard-integrity notices its removal only if it is on the committed floor (tap#2082)."""
    from tap.guards.guard_integrity import _MANIFEST_PATH
    from tap.ratchet import read_baseline_set

    assert guard.CoreNamesNoPluginGuard.slug in read_baseline_set(_MANIFEST_PATH)


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-1")
def test_product_health_runs_the_guard_in_the_booted_real_composition() -> None:
    """core_ci installs only fixtures, so product-health is where the installed-slug check bites (tap#2082)."""
    import yaml

    workflow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "product-health.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["boot-and-check"]["steps"]
    boot = next(i for i, s in enumerate(steps) if str(s.get("uses", "")).endswith("/ci-boot-wait"))
    runs = [i for i, s in enumerate(steps) if "guards --only core-names-no-plugin" in str(s.get("run", ""))]
    assert len(runs) == 1 and runs[0] > boot, "the guard runs once, after the stack is ready"
    step = steps[runs[0]]
    assert "exec -T web" in step["run"] and "--no-sync" in step["run"], "inside the booted stack, venv untouched"
    assert step["env"]["TAP_BOOT_PROFILE"] == "${{ inputs.product_slug }}"
    assert workflow["permissions"] == {"contents": "read"}
