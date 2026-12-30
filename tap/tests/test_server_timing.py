"""The Server-Timing header (req-tap-serving-server-timing)."""

from __future__ import annotations

import re

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client

pytestmark = pytest.mark.django_db

#: The whole header: three entries, numbers only, nothing else.
HEADER = re.compile(r"total;dur=(\d+\.\d), sql;dur=(\d+\.\d), sql_count;dur=(\d+)")


@pytest.fixture
def signed_in() -> Client:
    user = get_user_model().objects.create_superuser("timing", "t@example.com", "x" * 20)
    client = Client(SERVER_NAME="localhost")
    client.force_login(user)
    return client


@pytest.mark.spec("req-tap-serving-server-timing-1")
def test_signed_in_response_carries_the_header(signed_in: Client) -> None:
    # A page any signed-in user may open, capability or not.
    response = signed_in.get("/auth/no-access/")
    assert response.status_code == 200
    assert "Server-Timing" in response.headers


@pytest.mark.spec("req-tap-serving-server-timing-2")
def test_anonymous_response_carries_no_header() -> None:
    response = Client(SERVER_NAME="localhost").get("/__nav-index.json")
    # The login wall answers it, so the request went through the whole stack and still got none.
    assert response.status_code in (302, 401, 403)
    assert "Server-Timing" not in response.headers


@pytest.mark.spec("req-tap-serving-server-timing-3")
def test_values_are_well_formed(signed_in: Client) -> None:
    match = HEADER.fullmatch(signed_in.get("/auth/no-access/").headers["Server-Timing"])
    assert match, "the header is exactly total, sql and sql_count, each a number"
    total, sql, count = float(match[1]), float(match[2]), int(match[3])
    assert count >= 1, "a signed-in page loads its session from the database"
    assert 0 <= sql <= total


@pytest.mark.spec("req-tap-serving-server-timing-4")
def test_on_in_every_serving_profile() -> None:
    assert "tap.server_timing.ServerTimingMiddleware" in settings.MIDDLEWARE


@pytest.mark.spec("req-tap-serving-server-timing-5")
def test_static_file_carries_no_header(signed_in: Client) -> None:
    # WhiteNoise answers it before the session and authentication middleware run, so it has no user.
    response = signed_in.get(f"{settings.STATIC_URL}tap_web/css/auth.css")
    assert response.status_code == 200
    assert "Server-Timing" not in response.headers


@pytest.mark.spec("req-tap-serving-server-timing-6")
def test_response_with_the_header_varies_on_cookie(signed_in: Client) -> None:
    response = signed_in.get("/auth/no-access/")
    assert "Server-Timing" in response.headers
    vary = {v.strip().lower() for v in response.headers.get("Vary", "").split(",")}
    assert "cookie" in vary
