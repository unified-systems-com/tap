"""Multipart file parts need a route that takes them and a signed-in user (req-tap-serving-upload-gate, tap#1649).

CSRF is enforced on every client here: the hole is that ``CsrfViewMiddleware`` parses the body before
the login wall, and Django's test client skips that parse unless asked to enforce.
"""

from __future__ import annotations

import logging
from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile, UploadedFile
from django.core.files.uploadhandler import TemporaryFileUploadHandler
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.test import Client
from django.urls import include, path, reverse

from tap.uploads import UploadGateHandler, accepts_uploads
from tap_auth.middleware import TapLoginRequiredMiddleware

CSRF = "a" * 32  # an unmasked secret; Django accepts it as both cookie and form token
FILENAME = "do-not-log-7f3a.txt"
CEILING = 1024
PANEL_EDIT = "/panel/some-panel--00000000-0000-0000-0000-000000000000/edit/"


def _closed(request: HttpRequest) -> HttpResponse:
    # JSON, not a text body: the test view echoes a posted field, and a JSON response is not rendered
    # as HTML (CodeQL py/reflective-xss on PR 1653).
    return JsonResponse({"fields": request.POST.get("note", ""), "files": len(request.FILES)})


OPEN_VIEW_RAN: list[int] = []


@accepts_uploads(max_file_bytes=CEILING)
def _open(request: HttpRequest) -> HttpResponse:
    upload = request.FILES.get("doc")
    assert isinstance(upload, UploadedFile)
    size = upload.size or 0
    OPEN_VIEW_RAN.append(size)
    return JsonResponse({"got": size})


urlpatterns = [
    path("upload-gate-test/closed/", _closed),
    path("upload-gate-test/open/", _open),
    path("", include("tap.urls")),
]


@pytest.fixture
def upload_tmp(settings, tmp_path: Path) -> Path:
    """Send every file part to disk, in a directory the test can see is empty."""
    settings.FILE_UPLOAD_TEMP_DIR = str(tmp_path)
    settings.FILE_UPLOAD_MAX_MEMORY_SIZE = 0
    return tmp_path


def _client(user=None) -> Client:
    client = Client(SERVER_NAME="localhost", enforce_csrf_checks=True)
    client.cookies[settings.CSRF_COOKIE_NAME] = CSRF
    if user is not None:
        client.force_login(user)
    return client


def _with_file(size: int = 16) -> dict[str, object]:
    return {"csrfmiddlewaretoken": CSRF, "note": "hi", "doc": SimpleUploadedFile(FILENAME, b"x" * size)}


@pytest.fixture
def user(db):
    return get_user_model().objects.create_user(username="upload-gate-user", password="p" * 24)


@pytest.mark.spec("req-tap-serving-upload-gate-1")
@pytest.mark.django_db
def test_anonymous_file_part_refused_before_login(upload_tmp: Path) -> None:
    with (
        mock.patch.object(TemporaryFileUploadHandler, "new_file", autospec=True) as stored,
        mock.patch.object(TapLoginRequiredMiddleware, "process_view", autospec=True) as wall,
    ):
        response = _client().post(PANEL_EDIT, _with_file())
    assert response.status_code == 400
    assert not stored.called, "Django's temp-file handler saw the part"
    assert not wall.called, "the login wall ran before the refusal"
    assert list(upload_tmp.iterdir()) == []


@pytest.mark.spec("req-tap-serving-upload-gate-1")
@pytest.mark.urls(__name__)
def test_anonymous_file_part_refused_on_an_opted_in_route(upload_tmp: Path) -> None:
    """The opt-in alone admits nothing: with no signed-in session the part is refused (PR 1653 review)."""
    OPEN_VIEW_RAN.clear()
    with mock.patch.object(TemporaryFileUploadHandler, "new_file", autospec=True) as stored:
        response = _client().post("/upload-gate-test/open/", _with_file(CEILING))
    assert response.status_code == 400
    assert not stored.called, "Django's temp-file handler saw the part"
    assert OPEN_VIEW_RAN == [], "the opted-in view ran for an anonymous request"
    assert list(upload_tmp.iterdir()) == []


@pytest.mark.spec("req-tap-serving-upload-gate-2")
@pytest.mark.urls(__name__)
def test_signed_in_without_opt_in_refused(upload_tmp: Path, user) -> None:
    for url in (PANEL_EDIT, "/upload-gate-test/closed/"):
        response = _client(user).post(url, _with_file())
        assert response.status_code == 400, url
    assert list(upload_tmp.iterdir()) == []


@pytest.mark.spec("req-tap-serving-upload-gate-3")
@pytest.mark.urls(__name__)
def test_opted_in_route_accepts_under_ceiling(upload_tmp: Path, user) -> None:
    response = _client(user).post("/upload-gate-test/open/", _with_file(CEILING))
    assert response.status_code == 200
    assert response.json() == {"got": CEILING}


@pytest.mark.spec("req-tap-serving-upload-gate-4")
@pytest.mark.urls(__name__)
def test_opted_in_route_refuses_over_ceiling(upload_tmp: Path, user) -> None:
    OPEN_VIEW_RAN.clear()
    response = _client(user).post("/upload-gate-test/open/", _with_file(CEILING + 1))
    assert response.status_code == 400
    assert OPEN_VIEW_RAN == []
    assert list(upload_tmp.iterdir()) == []


@pytest.mark.spec("req-tap-serving-upload-gate-4")
def test_ceiling_is_required_and_positive() -> None:
    with pytest.raises(TypeError):
        accepts_uploads()  # type: ignore[call-arg]  # pylint: disable=missing-kwoa  # the omission IS the test
    for bad in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            accepts_uploads(max_file_bytes=bad)  # type: ignore[arg-type]


@pytest.mark.spec("req-tap-serving-upload-gate-2")
@pytest.mark.urls(__name__)
def test_inactive_user_refused(upload_tmp: Path, user) -> None:
    client = _client(user)
    user.is_active = False
    user.save(update_fields=["is_active"])
    response = client.post("/upload-gate-test/open/", _with_file())
    assert response.status_code == 400


@pytest.mark.spec("req-tap-serving-upload-gate-5")
@pytest.mark.urls(__name__)
def test_multipart_fields_without_a_file_unaffected(user) -> None:
    response = _client(user).post("/upload-gate-test/closed/", {"csrfmiddlewaretoken": CSRF, "note": "hi"})
    assert response.status_code == 200
    assert response.json() == {"fields": "hi", "files": 0}


@pytest.mark.spec("req-tap-serving-upload-gate-5")
def test_password_login_post_still_signs_in(user) -> None:
    client = _client()
    response = client.post(
        reverse("account_login"), {"csrfmiddlewaretoken": CSRF, "login": user.username, "password": "p" * 24}
    )
    assert response.status_code == 302
    assert client.session.get("_auth_user_id") == str(user.pk)


@pytest.mark.spec("req-tap-serving-upload-gate-6")
@pytest.mark.django_db
def test_refusal_logged_once_without_filename(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        response = _client().post(PANEL_EDIT, _with_file())
    assert response.status_code == 400
    gate = [r for r in caplog.records if r.name == "tap.uploads"]
    assert len(gate) == 1
    assert gate[0].levelno == logging.WARNING
    assert gate[0].getMessage().startswith("[aa00] ") and PANEL_EDIT in gate[0].getMessage()
    for record in caplog.records:
        assert FILENAME not in record.getMessage(), record.name
        assert FILENAME not in str(record.exc_info or ""), record.name


@pytest.mark.spec("req-tap-serving-upload-gate-7")
def test_gate_installed_first() -> None:
    first = settings.FILE_UPLOAD_HANDLERS[0]
    assert first == f"{UploadGateHandler.__module__}.{UploadGateHandler.__qualname__}"


@pytest.mark.spec("req-tap-serving-upload-gate-3")
def test_declaration_found_through_a_wrapper() -> None:
    from types import SimpleNamespace

    from tap.uploads import _declared_ceiling

    def wrapper(request: HttpRequest) -> HttpResponse:
        return _open(request)

    wrapper.__wrapped__ = _open  # type: ignore[attr-defined]
    request = HttpRequest()
    request.resolver_match = SimpleNamespace(func=wrapper)  # type: ignore[assignment]
    assert _declared_ceiling(request) == CEILING
    request.resolver_match = SimpleNamespace(func=_closed)  # type: ignore[assignment]
    assert _declared_ceiling(request) is None
