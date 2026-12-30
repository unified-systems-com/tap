"""The ``Server-Timing`` response header for signed-in users (req-tap-serving-server-timing).

Every response to a signed-in user says how long the server spent on it and how much of that
was SQL: ``total`` (milliseconds inside this middleware), ``sql`` (milliseconds inside database
execute calls, every alias) and ``sql_count`` (database execute calls made; an ``executemany`` is one
call). It carries numbers only, never a statement, a parameter or any value the request touched. An
anonymous response carries none, and neither does one answered before authentication (a static file).
Because the header depends on who is signed in, a response that carries it also varies on ``Cookie``.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import ExitStack
from typing import Any

from django.db import connections
from django.http import HttpRequest, HttpResponse
from django.utils.cache import patch_vary_headers


class _StatementClock:
    """A connection execute wrapper that counts execute calls and adds up their time."""

    def __init__(self) -> None:
        self.count = 0
        self.seconds = 0.0

    def __call__(self, execute: Callable[..., Any], sql: str, params: Any, many: bool, context: Any) -> Any:
        started = time.perf_counter()
        try:
            return execute(sql, params, many, context)
        finally:
            self.seconds += time.perf_counter() - started
            self.count += 1


class ServerTimingMiddleware:
    """Time the request and its SQL; tell a signed-in caller in ``Server-Timing``.

    Sits near the top of ``MIDDLEWARE`` so ``total`` covers the middleware below it and the view.
    Who is signed in is read on the way out, from the user the authentication middleware below
    attached to the request; a response that never reached it (a static file) has no user.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        clock = _StatementClock()
        started = time.perf_counter()
        with ExitStack() as stack:
            for alias in connections:
                stack.enter_context(connections[alias].execute_wrapper(clock))
            response = self.get_response(request)
        total_ms = (time.perf_counter() - started) * 1000
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            response["Server-Timing"] = (
                f"total;dur={total_ms:.1f}, sql;dur={clock.seconds * 1000:.1f}, sql_count;dur={clock.count}"
            )
            # The user may first be read here, after SessionMiddleware has decided on Vary, so a cache must
            # still be told this response differs by session.
            patch_vary_headers(response, ("Cookie",))
        return response
