"""Marking an operation deprecated, in its headers and its description together (req-tap-api-compat-1).

    @router.get("/old")
    @deprecated(since=datetime(2027, 1, 4, tzinfo=UTC), link="/api/x/new", sunset=None)
    def old(request): ...

The decorator adds ``Deprecation: @<epoch>`` (RFC 9745), ``Link: <link>; rel="deprecation"`` and, once a
removal date is fixed, ``Sunset`` (RFC 8594) to every response the view returns. At mount,
:func:`apply_deprecations` marks the same operations ``deprecated: true`` in ``/api/openapi.json``, so
the headers and the schema cannot disagree.

A refusal raised before the view runs carries no headers, and so does an off mount's 404 (deferred item 5
of #1783): its headers would reveal a switched-off operation.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from email.utils import format_datetime
from typing import Any, Final

from django.http import HttpResponseBase

_MARK: Final = "_tap_api_deprecation"


@dataclass(frozen=True)
class Deprecation:
    since: datetime
    link: str
    sunset: datetime | None

    def headers(self) -> dict[str, str]:
        values = {
            "Deprecation": f"@{int(self.since.timestamp())}",
            "Link": f'<{self.link}>; rel="deprecation"',
        }
        if self.sunset is not None:
            values["Sunset"] = format_datetime(self.sunset, usegmt=True)
        return values


def add_headers[R](response: R, notice: Deprecation) -> R:
    """Set ``notice``'s headers on an ``HttpResponse``; a Link already present is kept beside ours."""
    if isinstance(response, HttpResponseBase):
        for name, value in notice.headers().items():
            if name == "Link" and response.has_header("Link"):
                value = f"{response['Link']}, {value}"
            response[name] = value
    return response


def deprecated(
    *, since: datetime, link: str, sunset: datetime | None
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Deprecate a Ninja operation. ``since`` and ``sunset`` must be timezone-aware; ``sunset`` is
    stated, ``None`` until a removal date is fixed.

    Put it under the router's ``@router.get(...)`` line, so it wraps the view. It only marks the view;
    :func:`apply_deprecations` does the rest at mount.
    """
    if since.tzinfo is None or (sunset is not None and sunset.tzinfo is None):
        raise ValueError("deprecation dates must be timezone-aware")
    notice = Deprecation(since=since, link=link, sunset=sunset)

    def decorate(view: Callable[..., Any]) -> Callable[..., Any]:
        if inspect.iscoroutinefunction(view):
            # The header wrapper runs a synchronous operation; an async view would go unawaited.
            raise TypeError(f"@deprecated supports synchronous views only; {view.__name__} is async")

        @functools.wraps(view)
        def wrapper(request: Any, *args: Any, **kwargs: Any) -> Any:
            request._tap_api_view_ran = True
            return view(request, *args, **kwargs)

        setattr(wrapper, _MARK, notice)
        return wrapper

    return decorate


def _with_headers(run: Callable[..., Any], notice: Deprecation) -> Callable[..., Any]:
    @functools.wraps(run)
    def wrapped(request: Any, *args: Any, **kwargs: Any) -> Any:
        response = run(request, *args, **kwargs)
        # Only a response the view produced: a refusal (401, or an off mount's 404) raised before the
        # view ran carries no notice, so it reveals nothing.
        if getattr(request, "_tap_api_view_ran", False):
            add_headers(response, notice)
        return response

    return wrapped


def apply_deprecations(api: Any) -> None:
    """For every bound operation whose view carries a deprecation: mark it ``deprecated`` in the OpenAPI
    document and add the notice's headers to each response its view produces.

    TAP-IMPLEMENTS: req-tap-api-compat@a66f1dd5fe5d/78959a4e0d57 (surface) — one decorator drives both the headers and the OpenAPI deprecated flag
    """
    for bound in api._get_bound_routers():
        for path_view in bound.path_operations.values():
            for operation in path_view.operations:
                notice = getattr(operation.view_func, _MARK, None)
                if notice is None:
                    continue
                operation.deprecated = True
                operation.run = _with_headers(operation.run, notice)
