"""Core web code names no plugin's route.

`tap_web.urls` once pinned five `/samsite/<type>/<uuid>` routes to bare entity types the grid no
longer registers, and the `batch-list` panel linked every row to administrivia's page. A plugin's
page is the plugin's to declare: a Page slug in its own bundle, reached by query parameters through
the catch-all, and a link target in its own panel config.

The URLconf check stays here, with its declared prefix set, rather than in the `core-names-no-plugin`
guard: that guard derives core's routes from the URLconf, so a plugin route added to `tap_web.urls`
would read to it as core.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

# The only URL prefixes tap_web routes itself; everything else is a Page, resolved by the catch-all.
CORE_ROUTES = {"panel/", "object/", "__nav-index.json", "", "<path:page_slug>"}


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-3")
def test_tap_web_urls_route_only_core_prefixes() -> None:
    from tap_web.urls import urlpatterns

    routes = {str(p.pattern) for p in urlpatterns}
    plugin = {r for r in routes if not any(r == c or (c.endswith("/") and r.startswith(c)) for c in CORE_ROUTES)}
    assert not plugin, f"tap_web routes a plugin's path — seed a Page in the plugin's bundle instead: {sorted(plugin)}"


def _declared_core_segments() -> set[str]:
    """Top-level segments core declares: core apps' reserved prefixes, Django admin, the favicon, tap_web's own."""
    from django.apps import apps

    from tap_web.reserved import normalize_prefix

    declared = {"admin", "favicon.ico"} | {c.strip("/") for c in CORE_ROUTES if c and not c.startswith("<")}
    for config in apps.get_app_configs():
        if config.name.startswith("tap_plugin."):
            continue
        for prefix in getattr(config, "reserved_url_prefixes", []) or []:
            declared.add(normalize_prefix(prefix).lstrip("/").split("/", 1)[0])
    return declared


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-3")
def test_root_urlconf_routes_only_declared_core_prefixes() -> None:
    """Every top-level segment the whole root URLconf serves, through its `""` includes, is one core declares.

    The guard takes core's routes from the URLconf, so this is what stops a plugin prefix added to any
    included urlconf (not only `tap_web.urls`) from becoming "core" there.
    """
    from django.urls import get_resolver

    from tap.guards.core_names_no_plugin import urlconf_segments

    undeclared = urlconf_segments(get_resolver().url_patterns) - _declared_core_segments()
    assert not undeclared, f"the root URLconf serves undeclared top-level prefixes: {sorted(undeclared)}"


@pytest.mark.spec("req-tap-plugin-arch-core-names-no-plugin-3")
def test_a_plugin_prefix_inside_an_included_urlconf_is_undeclared() -> None:
    from django.http import HttpResponse
    from django.urls import include, path, re_path

    def view(request: object) -> HttpResponse:
        return HttpResponse()

    from tap.guards.core_names_no_plugin import urlconf_segments

    patterns = [path("", include([path("consumer/page/", view), re_path(r"^\.well-known/x$", view)]))]
    segments = urlconf_segments(patterns)
    assert segments == {"consumer", ".well-known"}
    assert segments - _declared_core_segments() == {"consumer"}


class _FakeBatches:
    def __init__(self, batches: list[Any]) -> None:
        self._batches = batches

    def order_by(self, *_: str) -> list[Any]:
        return self._batches


def _batch(entity_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        name="b", source="s", status="closed", started_at=None, closed_at=None, entity_id=entity_id
    )


@pytest.fixture
def one_batch(monkeypatch: pytest.MonkeyPatch) -> str:
    from tap_web.panels import batch_list

    entity_id = "019e5530-e02d-7389-b7b9-131c8fdfc60c"
    monkeypatch.setattr(batch_list, "Batch", SimpleNamespace(objects=_FakeBatches([_batch(entity_id)])))
    return entity_id


@pytest.mark.spec("req-web-batch-viewer-roster-3")
def test_batch_list_rows_are_inert_without_a_configured_detail_page(one_batch: str) -> None:
    from tap_web.panels.batch_list import build_context

    ctx = build_context(SimpleNamespace(entity_id="p", config={}), None)
    assert ctx["rows"][0]["_url"] == ""


@pytest.mark.spec("req-web-batch-viewer-roster-3")
def test_batch_list_rows_link_to_the_configured_detail_page(one_batch: str) -> None:
    from tap_web.panels.batch_list import build_context

    panel = SimpleNamespace(entity_id="p", config={"detail_page_slug": "/some/batch"})
    assert build_context(panel, None)["rows"][0]["_url"] == f"/some/batch?batch_entity_id={one_batch}"
    panel.config["entity_id_var"] = "b"
    assert build_context(panel, None)["rows"][0]["_url"] == f"/some/batch?b={one_batch}"
