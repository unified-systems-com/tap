"""The API root, the retired v1 surface, and core's moved callers (spec-tap-api-v0)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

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


RETIRED = [
    "/api/v1",
    "/api/v1/",
    "/api/v1/entity-types/",
    "/api/v1/searches/x/execute",
    "/api/v1/plugins/tap_grid/entity-types/",
]


@pytest.mark.spec("req-tap-api-route-shape-3")
@pytest.mark.parametrize("path", RETIRED)
@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE", "TRACE"])
def test_no_global_version(logged_in_client: Client, path: str, method: str) -> None:
    """/api/v1 and everything under it answers 404 to every standard method, with no notice."""
    response = logged_in_client.generic(method, path, b"{}", content_type="application/json")
    assert response.status_code == 404
    assert "Deprecation" not in response


@pytest.mark.spec("req-tap-api-route-shape-3")
def test_no_global_version_never_a_csrf_403(django_user_model: Any) -> None:
    """With CSRF enforced, a session POST with no token, and a token-bearing one, still get 404."""
    from django.contrib.auth.models import Group

    user = django_user_model.objects.create_user(username="v1csrf", password="x")
    user.groups.add(Group.objects.get(name="tap_admin"))
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    for path in RETIRED:
        assert client.post(path, {}, content_type="application/json").status_code == 404, path
        assert (
            Client(enforce_csrf_checks=True)
            .post(path, {}, content_type="application/json", HTTP_AUTHORIZATION="Bearer x")
            .status_code
            == 404
        ), path
    assert client.get("/api/tap_grid/entity-types/").status_code == 200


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
