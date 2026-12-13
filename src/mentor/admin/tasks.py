"""Housekeeping for the admin dashboard data (D96): old `ai_calls` and `app_errors` rows are
dropped after `RETENTION_DAYS`, so these tables don't grow forever. Runs daily in the worker."""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from mentor.ai.usage import AiCall
from mentor.app_errors import AppError
from mentor.db import get_sessionmaker
from mentor.worker import JOBS_QUEUE, app

log = logging.getLogger(__name__)

RETENTION_DAYS = 90


async def prune(db: AsyncSession, *, now: datetime | None = None) -> dict[str, int]:
    """Delete rows older than the retention window. Returns how many of each were removed."""
    cutoff = (now or datetime.now(UTC)) - timedelta(days=RETENTION_DAYS)
    removed = {}
    for model in (AiCall, AppError):
        result = await db.execute(delete(model).where(model.created_at < cutoff))
        removed[model.__tablename__] = int(getattr(result, "rowcount", 0) or 0)
    await db.commit()
    return removed


@app.periodic(cron="23 3 * * *")
@app.task(name="prune_observability", queue=JOBS_QUEUE, pass_context=False)
async def prune_observability(timestamp: int) -> None:
    async with get_sessionmaker()() as db:
        removed = await prune(db)
    log.info("pruned old dashboard rows: %s", removed)
