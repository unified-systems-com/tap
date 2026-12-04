"""Refuse multipart file parts unless the route opts in and the user is signed in (req-tap-serving-upload-gate).

``CsrfViewMiddleware`` reads ``request.POST`` before the login wall runs, which parses a multipart
body, and Django streams up to ``DATA_UPLOAD_MAX_NUMBER_FILES`` file parts of unbounded size to the
worker's temp dir. ``UploadGateHandler``, first in ``FILE_UPLOAD_HANDLERS``, sees each file part
before Django's own handlers store a byte of it, and refuses it unless the resolved view carries
``accepts_uploads`` and the session belongs to an active user.

The decorator lives here, beside the handler that reads it, rather than in ``tap_files``: the gate
is installed for every route whether or not the file store is enabled, and any core or plugin view
that takes an upload opts in through this one place. ``tap_files`` imports it; ``tap`` imports no app.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, NoReturn, TypeVar

from django.contrib.auth import get_user
from django.core.exceptions import SuspiciousMultipartForm
from django.core.files.uploadhandler import FileUploadHandler
from django.http import HttpRequest

logger = logging.getLogger(__name__)

_MARK = "tap_accepts_uploads_max_file_bytes"
_View = TypeVar("_View", bound=Callable[..., Any])


class UploadRefused(SuspiciousMultipartForm):
    """A file part the gate refused. A ``SuspiciousOperation``, so Django answers 400.

    Not ``StopUpload``: ``MultiPartParser`` catches that and returns the fields parsed so far as if the
    body had ended, so the view would run on a silently truncated form. This exception escapes
    ``parse()`` (which closes the completed upload files), and ``_load_post_and_files`` does not catch it,
    so it propagates out of whichever middleware or view read ``request.POST`` and becomes a 400. The
    rest of the body is never read.
    """


def accepts_uploads(*, max_file_bytes: int) -> Callable[[_View], _View]:
    """Declare that a view accepts multipart file parts, each at most ``max_file_bytes`` long.

    The ceiling is required and has no default (req-tap-serving-upload-gate-4): a route that takes
    uploads states how large one may be.
    """
    if isinstance(max_file_bytes, bool) or not isinstance(max_file_bytes, int) or max_file_bytes < 1:
        raise ValueError(f"accepts_uploads: max_file_bytes must be a positive int, got {max_file_bytes!r}")

    def mark(view: _View) -> _View:
        setattr(view, _MARK, max_file_bytes)
        return view

    return mark


def _declared_ceiling(request: HttpRequest) -> int | None:
    """The resolved view's ``accepts_uploads`` ceiling, looked for through any ``__wrapped__`` chain."""
    match = getattr(request, "resolver_match", None)
    func: Any = match.func if match is not None else None
    while func is not None:
        ceiling = getattr(func, _MARK, None)
        if ceiling is not None:
            return int(ceiling)
        func = getattr(func, "__wrapped__", None)
    return None


def _signed_in(request: HttpRequest) -> bool:
    """Whether the session belongs to an active user.

    ``AuthenticationMiddleware`` has not run when CSRF parses the body, so ``request.user`` may not
    exist yet. ``django.contrib.auth.get_user`` is what that middleware itself calls: it reads the
    session's user and backend keys, loads the user through the backend (which refuses an inactive
    one) and checks the session's auth hash.
    """
    if not hasattr(request, "session"):
        return False
    user = get_user(request)
    return bool(user.is_authenticated and user.is_active)


class UploadGateHandler(FileUploadHandler):
    """First upload handler: refuse a file part before any later handler stores a byte of it.

    TAP-IMPLEMENTS: req-tap-serving-upload-gate@2ce2ac236a3c/9a334c6728c1 (enforcement) — the one place a
    multipart file part is admitted or refused.
    """

    ceiling: int | None = None

    def new_file(self, field_name: str, file_name: str, *args: Any, **kwargs: Any) -> None:
        request = self.request
        self.ceiling = _declared_ceiling(request) if request is not None else None
        if request is None or self.ceiling is None:
            self._refuse("route does not accept uploads")
        if not _signed_in(request):
            self._refuse("no signed-in user")
        super().new_file(field_name, file_name, *args, **kwargs)

    def receive_data_chunk(self, raw_data: bytes, start: int) -> bytes:
        if self.ceiling is not None and start + len(raw_data) > self.ceiling:
            self._refuse("file part exceeds the route's max_file_bytes")
        return raw_data

    def file_complete(self, file_size: int) -> None:
        return None

    def _refuse(self, reason: str) -> NoReturn:
        # The path and the reason only: the filename and the bytes are the client's, and stay out of logs.
        path = self.request.path if self.request is not None else "?"
        logger.warning("[aa00] multipart file part refused: path=%s reason=%s", path, reason)
        # A part refused mid-stream has its first chunks in a later handler's file, and parse() closes only
        # completed files on an exception. Close it here, as the parser's own _close_files does, so a
        # temporary file is removed now rather than whenever it is garbage-collected.
        for handler in getattr(self.request, "upload_handlers", ()):
            if handler is not self and hasattr(handler, "file"):
                handler.file.close()
        raise UploadRefused(f"multipart file part refused: {reason}")
