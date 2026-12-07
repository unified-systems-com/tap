"""The API root, the v1 transition mount, and core's moved callers (spec-tap-api-v0)."""

from __future__ import annotations

import logging
import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.test import Client

from tap_api.transition import MOVED_AT
from tap_auth.audit import MESSAGE_CODE

pytestmark = pytest.mark.django_db
REPO = Path(__file__).resolve().parents[2]
DEPRECATION = f"@{int(MOVED_AT.timestamp())}"


def _audits(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [r.__dict__["message_data"] for r in caplog.records if getattr(r, "message_code", None) == MESSAGE_CODE]


class TestRoot:
    def test_version_info(self, client: Client) -> None:
        data = client.get("/api/").json()
        assert data == {"version": "1", "latest": True}

    def test_unauthenticated_rejected(self, client: Client) -> None:
        assert client.get("/api/tap_grid/entity-types/").status_code == 401


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
@pytest.mark.spec("req-tap-api-v1-transition-1")
def test_a_stored_search_post_runs_once_through_v1(logged_in_client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    from tap_grid.api import searches
    from tap_grid.models import Search
    from tap_grid.search import execute_search as real

    search = Search.objects.create(
        name="All Sources",
        search_type="orm",
        root="node",
        definition={"filters": {"entity_type": "grid_fixtures__constrained_source"}},
    )
    calls: list[object] = []

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(searches, "execute_search", counted)
    response = logged_in_client.post(
        f"/api/v1/searches/{search.entity_id}/execute", data={}, content_type="application/json", follow=False
    )
    assert response.status_code == 200
    assert "nodes" in response.json()
    assert response["Deprecation"] == DEPRECATION
    assert len(calls) == 1


class TestTransition:
    @pytest.mark.spec("req-tap-api-v1-transition-1")
    @pytest.mark.spec("req-tap-api-v1-transition-3")
    def test_served_not_redirected(self, logged_in_client: Client) -> None:
        old = logged_in_client.get("/api/v1/entity-types/?kind=node")
        new = logged_in_client.get("/api/tap_grid/entity-types/?kind=node")
        assert old.status_code == 200
        assert old.json() == new.json()
        assert old["Deprecation"] == DEPRECATION
        assert old["Link"] == '</api/docs>; rel="deprecation"'
        assert "Sunset" not in old
        assert logged_in_client.get("/api/v1/").json() == {"version": "1", "latest": True}
        paths = logged_in_client.get("/api/openapi.json").json()["paths"]
        assert not [p for p in paths if p.startswith("/api/v1")]

    @pytest.mark.spec("req-tap-api-v1-transition-1")
    def test_a_post_keeps_its_body(self, logged_in_client: Client) -> None:
        body = {"query": "MATCH (n) RETURN n LIMIT 1"}
        old = logged_in_client.post("/api/v1/gryphon/execute", body, content_type="application/json")
        new = logged_in_client.post("/api/tap_grid/gryphon/execute", body, content_type="application/json")
        assert old.status_code == new.status_code
        assert old.json() == new.json()

    @pytest.mark.spec("req-tap-api-v1-transition-2")
    def test_plugin_paths_follow_with_the_query(self, logged_in_client: Client) -> None:
        old = logged_in_client.get("/api/v1/plugins/tap_grid/entity-types/?kind=edge")
        assert old.status_code == 200
        assert old.json() == logged_in_client.get("/api/tap_grid/entity-types/?kind=edge").json()

    @pytest.mark.spec("req-tap-api-v1-transition-6")
    def test_csrf_parity(self, django_user_model: Any) -> None:
        from django.contrib.auth.models import Group

        user = django_user_model.objects.create_user(username="csrf", password="x")
        user.groups.add(Group.objects.get(name="tap_admin"))
        client = Client(enforce_csrf_checks=True)
        client.force_login(user)
        url = f"searches/{uuid.uuid4()}/execute"
        for path in (f"/api/v1/{url}", f"/api/tap_grid/{url}"):
            assert client.post(path, {}, content_type="application/json").status_code == 403, path

    @pytest.mark.spec("req-tap-api-v1-transition-4")
    def test_session_only_enforced(self, client: Client, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.INFO, logger="tap_auth")
        response = client.post(
            "/api/v1/plugins/tap_grid/gryphon/execute",
            {},
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer x",
        )
        assert response.status_code == 401
        assert response["WWW-Authenticate"] == 'Bearer error="invalid_token"'
        assert response["Deprecation"] == DEPRECATION
        assert response.content == b""
        audits = _audits(caplog)
        assert len(audits) == 1 and audits[0]["mount"] == "/api/v1/"

    @pytest.mark.spec("req-tap-api-v1-transition-5")
    @pytest.mark.parametrize("path", ["/api/v1/plugins/nosuch/x", "/api/v1/plugins/tap_grid", "/api/v1/other/"])
    def test_unknown_paths_answer_404(self, logged_in_client: Client, path: str) -> None:
        assert logged_in_client.get(path).status_code == 404


@pytest.mark.spec("req-tap-api-core-routes-2")
def test_no_core_runtime_caller_names_the_old_surface() -> None:
    allowed = {REPO / "tap_api" / "transition.py", REPO / "tap_api" / "urls.py"}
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
