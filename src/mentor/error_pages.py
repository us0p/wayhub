"""Error pages for people (D103).

A browser that asks for HTML gets a page in the app's style, with a way back. Anything else (htmx,
fetch, curl) keeps the plain answer, so no client that parses the JSON changes. A user without the
admin plan opening `/admin` sees the same 404 as any wrong address: nothing says the page exists.
The 500 page never shows what went wrong (D58); the error itself is recorded by `app_errors`.
"""

import logging
from collections.abc import Mapping

from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response

from mentor.security import SECURITY_HEADERS
from mentor.web import templates

log = logging.getLogger(__name__)

PAGE_STATUSES = frozenset({403, 404, 405})


def wants_html(request: Request) -> bool:
    """A page navigation (the browser lists text/html first), not an htmx swap or an API call."""
    return "text/html" in request.headers.get("accept", "") and "hx-request" not in request.headers


def _page(request: Request, status: int, headers: Mapping[str, str] | None = None) -> Response:
    response: Response = templates.TemplateResponse(
        request,
        "errors/page.html",
        {"status": status},
        status_code=status,
        headers=dict(headers or {}),
    )
    return response


async def http_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, StarletteHTTPException)  # registered for this class only
    if exc.status_code in PAGE_STATUSES and wants_html(request):
        return _page(request, exc.status_code, exc.headers)
    return await http_exception_handler(request, exc)


def server_error(request: Request) -> Response:
    """The answer to an unhandled error: the 500 page for a browser, plain text otherwise. Never
    raises: if the page itself cannot be drawn, the plain text goes out."""
    if wants_html(request):
        try:
            response = _page(request, 500)
            # The outermost error middleware answers outside the security-headers one.
            for name, value in SECURITY_HEADERS.items():
                response.headers.setdefault(name, value)
            return response
        except Exception:  # the error page must not fail on top of an error
            log.warning("could not draw the 500 page", exc_info=True)
    return PlainTextResponse("Internal Server Error", status_code=500)
