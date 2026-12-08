"""The API root, the retired v1 surface, and core's moved callers (spec-tap-api-v0)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.conf import settings as django_settings
from django.test import Client

pytestmark = pytest.mark.django_db
REPO = Path(__file__).resolve().parents[2]


class TestRoot:
    def test_version_info(self, client: Client) -> None:
        data = client.get("/api/").json()
        assert data == {"version": "1", "latest": True}

    def test_unauthenticated_rejected(self, client: Client) -> None:
        assert client.get("/api/tap_grid/entity-types/").status_code == 401


@pytest.mark.spec("req-tap-api-route-shape-3")
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1",
        "/api/v1/",
        "/api/v1/entity-types/",
        "/api/v1/searches/x/execute",
        "/api/v1/plugins/tap_grid/entity-types/",
    ],
)
def test_no_global_version(logged_in_client: Client, path: str) -> None:
    """After the transition release, /api/v1/<anything> answers 404, and the new path still answers."""
    assert logged_in_client.get(path).status_code == 404
    assert logged_in_client.post(path, {}, content_type="application/json").status_code == 404
    assert "Deprecation" not in logged_in_client.get(path)
    assert logged_in_client.get("/api/tap_grid/entity-types/").status_code == 200


@pytest.mark.spec("req-tap-api-core-routes-2")
def test_no_core_runtime_caller_names_the_old_surface() -> None:
    allowed: set[Path] = set()
    offenders = []
    for app in (
        "tap",
        "tap_api",
        "tap_auth",
        "tap_boot",
        "tap_cares",
        "tap_grid",
        "tap_health",
        "tap_plugins",
        "tap_viz",
        "tap_web",
    ):
        for file in (REPO / app).rglob("*"):
            if file.suffix not in {".py", ".js", ".html"} or "tests" in file.parts or "specs" in file.parts:
                continue
            if file in allowed:
                continue
            # A string literal naming the old surface (quoted, or a JS template); an RST ``literal`` in a
            # docstring is prose, not a call site.
            if re.search(r"(?<!`)[\"'`]/api/v1/", file.read_text(errors="ignore")):
                offenders.append(str(file.relative_to(REPO)))
    assert offenders == []


@pytest.mark.spec("req-tap-api-body-bound-1")
def test_the_body_bound_is_declared() -> None:
    assert django_settings.DATA_UPLOAD_MAX_MEMORY_SIZE == 2621440
    assert re.search(r"^DATA_UPLOAD_MAX_MEMORY_SIZE = 2621440$", (REPO / "tap/settings.py").read_text(), re.M)
    # The nginx deploy value the entrypoint documents and its image test boots with.
    assert "(e.g. 2621440)" in (REPO / "docker/nginx/entrypoint.sh").read_text()
    assert '"TAP_NGINX_CLIENT_MAX_BODY_SIZE": "2621440"' in (REPO / "tap/tests/test_tap_nginx_image.py").read_text()


@pytest.mark.spec("req-tap-api-body-bound-2")
def test_over_the_bound_is_refused(logged_in_client: Client) -> None:
    body = b'{"query": "' + b"x" * 2621440 + b'"}'
    response = logged_in_client.post("/api/tap_grid/gryphon/execute", body, content_type="application/json")
    assert response.status_code in (400, 413)
