"""Server errors for the admin dashboard (D96).

An unhandled exception in a request is stored as one `AppError` row: the exception class, where
it was raised (`ai.errors.describe`: types and code locations) and the route pattern. Never the
exception message, the URL or anything the user wrote (D58, LGPD). The row is written in its own
short transaction and any failure here is logged and dropped, so recording an error can never
make things worse. There is no Sentry (D96): this is enough to see what breaks and how often.
"""

import logging
import uuid
from datetime import datetime

from sqlalchemy import Index, String
from sqlalchemy.orm import Mapped, mapped_column
from starlette.requests import Request
from starlette.responses import Response

from mentor.ai.errors import describe
from mentor.db import Base, get_sessionmaker
from mentor.models import created_at, uuid_pk

log = logging.getLogger(__name__)


class AppError(Base):
    """One unhandled server error. Holds no user id, URL or message by design (D96)."""

    __tablename__ = "app_errors"
    __table_args__ = (Index("ix_app_errors_created_at", "created_at"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    method: Mapped[str] = mapped_column(String(10))
    route: Mapped[str | None] = mapped_column(String(200))  # the pattern, e.g. /vagas/{job_id}
    exc_type: Mapped[str] = mapped_column(String(120))
    location: Mapped[str] = mapped_column(String(400))  # `describe(exc)`: types and code spots
    created_at: Mapped[datetime] = created_at()


def route_of(request: Request) -> str | None:
    """The matched route's pattern (ids stay as `{name}`), or None if no route matched."""
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    return path[:200] if isinstance(path, str) else None


def build(request: Request, exc: BaseException) -> AppError:
    return AppError(
        method=request.method[:10],
        route=route_of(request),
        exc_type=type(exc).__name__[:120],
        location=describe(exc)[:400],
    )


async def store_error(error: AppError) -> None:
    async with get_sessionmaker()() as db:
        db.add(error)
        await db.commit()


async def handle(request: Request, exc: Exception) -> Response:
    """Exception handler for anything unhandled: record it, answer like Starlette would."""
    try:
        await store_error(build(request, exc))
    except Exception as failure:
        log.warning("could not record a server error: %s", describe(failure))
    from mentor.error_pages import server_error  # late: it imports the template engine

    return server_error(request)
