"""Errors and health for the admin dashboard (D96).

Errors come from `app_errors` (unhandled server errors) and from the failed rows of `ai_calls`.
Health reads the Procrastinate tables directly (they are outside the ORM): queue counts by
status, how long the oldest waiting task has waited and whether a worker's heartbeat is fresh.
Like the rest of the dashboard it shows counts, class names and dates only, never user content.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from mentor.admin.costs import DEFAULT_PERIOD, LOCAL_TZ, PERIODS, period_start
from mentor.ai.usage import AiCall
from mentor.app_errors import AppError
from mentor.cv.models import CV, CVStatus
from mentor.jobs.models import JobPosting, JobStatus
from mentor.models import LOST_AFTER

RECENT = 30
TOP = 10
# The worker beats every few seconds; a heartbeat older than this means it is gone.
WORKER_STALE_AFTER = timedelta(seconds=90)
# A task waiting longer than this is worth a look (the worker is down, stuck or overloaded).
QUEUE_WAIT_WARNING = timedelta(minutes=5)


@dataclass(frozen=True)
class ErrorGroup:
    exc_type: str
    route: str | None
    count: int
    last_at: datetime
    location: str  # where the latest one was raised


@dataclass(frozen=True)
class DayCount:
    day: str
    count: int


@dataclass(frozen=True)
class AiFailure:
    feature: str
    error_type: str
    count: int


@dataclass(frozen=True)
class ErrorsReport:
    days: int
    total: int
    groups: list[ErrorGroup]
    by_day: list[DayCount]
    recent: list[AppError]
    ai_failures: list[AiFailure]
    ai_calls: int
    periods: tuple[int, ...] = PERIODS


@dataclass(frozen=True)
class Worker:
    online: bool
    last_heartbeat: datetime | None
    count: int


@dataclass(frozen=True)
class Queue:
    by_status: dict[str, int]
    failed_by_task: dict[str, int]
    oldest_waiting: timedelta | None

    @property
    def slow(self) -> bool:
        return self.oldest_waiting is not None and self.oldest_waiting > QUEUE_WAIT_WARNING


@dataclass(frozen=True)
class Health:
    db_ok: bool
    worker: Worker
    queue: Queue
    lost_jobs: int
    lost_cvs: int
    failed_jobs: int
    failed_cvs: int
    errors_24h: int
    ai_failures_24h: int
    checked_at: datetime

    @property
    def problems(self) -> list[str]:
        """Short keys of what needs attention, for the banner (the template words them)."""
        found = []
        if not self.db_ok:
            found.append("db")
        if not self.worker.online:
            found.append("worker")
        if self.queue.slow:
            found.append("queue")
        if self.lost_jobs or self.lost_cvs:
            found.append("lost")
        if self.errors_24h:
            found.append("errors")
        return found


async def errors_report(
    db: AsyncSession, days: int = DEFAULT_PERIOD, *, now: datetime | None = None
) -> ErrorsReport:
    days = days if days in PERIODS else DEFAULT_PERIOD
    now = now or datetime.now(UTC)
    since = period_start(days, now)
    in_period = AppError.created_at >= since

    group_rows = await db.execute(
        select(
            AppError.exc_type,
            AppError.route,
            func.count(),
            func.max(AppError.created_at),
        )
        .where(in_period)
        .group_by(AppError.exc_type, AppError.route)
        .order_by(func.count().desc(), AppError.exc_type)
        .limit(TOP)
    )
    groups = []
    for exc_type, route, count, last_at in group_rows:
        # Where the latest one of this group was raised.
        location = await db.scalar(
            select(AppError.location)
            .where(AppError.exc_type == exc_type, AppError.created_at == last_at)
            .where(AppError.route.is_(None) if route is None else AppError.route == route)
            .limit(1)
        )
        groups.append(ErrorGroup(exc_type, route, count, last_at, location or ""))

    day_expr = func.date(func.timezone("America/Sao_Paulo", AppError.created_at))
    per_day: dict[date, int] = {
        day: count
        for day, count in await db.execute(
            select(day_expr, func.count()).where(in_period).group_by(day_expr)
        )
    }
    today = now.astimezone(LOCAL_TZ).date()
    by_day = [
        DayCount((d := today - timedelta(days=offset)).isoformat(), per_day.get(d, 0))
        for offset in range(days - 1, -1, -1)
    ]

    recent = list(
        await db.scalars(
            select(AppError).where(in_period).order_by(AppError.created_at.desc()).limit(RECENT)
        )
    )

    ai_rows = await db.execute(
        select(AiCall.feature, func.coalesce(AiCall.error_type, "?"), func.count())
        .where(AiCall.created_at >= since, AiCall.ok.is_(False))
        .group_by(AiCall.feature, AiCall.error_type)
        .order_by(func.count().desc(), AiCall.feature)
        .limit(TOP)
    )
    ai_calls = await db.scalar(select(func.count()).where(AiCall.created_at >= since))
    return ErrorsReport(
        days=days,
        total=sum(per_day.values()),
        groups=groups,
        by_day=by_day,
        recent=recent,
        ai_failures=[AiFailure(feature, error, count) for feature, error, count in ai_rows],
        ai_calls=int(ai_calls or 0),
    )


async def _queue(db: AsyncSession, now: datetime) -> Queue:
    by_status = {
        status: count
        for status, count in await db.execute(
            text("SELECT status::text, count(*) FROM procrastinate_jobs GROUP BY 1")
        )
    }
    failed_by_task = {
        task: count
        for task, count in await db.execute(
            text(
                "SELECT task_name, count(*) FROM procrastinate_jobs "
                "WHERE status = 'failed' GROUP BY 1 ORDER BY 2 DESC, 1"
            )
        )
    }
    waiting_since = await db.scalar(
        text(
            "SELECT min(e.at) FROM procrastinate_events e "
            "JOIN procrastinate_jobs j ON j.id = e.job_id "
            "WHERE j.status = 'todo' AND e.type = 'deferred' "
            "AND (j.scheduled_at IS NULL OR j.scheduled_at <= now())"
        )
    )
    return Queue(
        by_status=by_status,
        failed_by_task=failed_by_task,
        oldest_waiting=(now - waiting_since) if waiting_since else None,
    )


async def _worker(db: AsyncSession, now: datetime) -> Worker:
    row = (
        await db.execute(text("SELECT count(*), max(last_heartbeat) FROM procrastinate_workers"))
    ).one()
    count, beat = int(row[0]), row[1]
    return Worker(
        online=beat is not None and now - beat <= WORKER_STALE_AFTER,
        last_heartbeat=beat,
        count=count,
    )


async def health(db: AsyncSession, *, now: datetime | None = None) -> Health:
    now = now or datetime.now(UTC)
    try:
        await db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    lost_before = now - LOST_AFTER
    day_ago = now - timedelta(hours=24)
    lost_jobs = await db.scalar(
        select(func.count()).where(
            JobPosting.status.in_([JobStatus.QUEUED, JobStatus.PROCESSING]),
            JobPosting.requested_at < lost_before,
        )
    )
    lost_cvs = await db.scalar(
        select(func.count()).where(CV.status == CVStatus.PENDING, CV.requested_at < lost_before)
    )
    failed_jobs = await db.scalar(select(func.count()).where(JobPosting.status == JobStatus.FAILED))
    failed_cvs = await db.scalar(select(func.count()).where(CV.status == CVStatus.FAILED))
    errors_24h = await db.scalar(select(func.count()).where(AppError.created_at >= day_ago))
    ai_failures_24h = await db.scalar(
        select(func.count()).where(AiCall.created_at >= day_ago, AiCall.ok.is_(False))
    )
    return Health(
        db_ok=db_ok,
        worker=await _worker(db, now),
        queue=await _queue(db, now),
        lost_jobs=int(lost_jobs or 0),
        lost_cvs=int(lost_cvs or 0),
        failed_jobs=int(failed_jobs or 0),
        failed_cvs=int(failed_cvs or 0),
        errors_24h=int(errors_24h or 0),
        ai_failures_24h=int(ai_failures_24h or 0),
        checked_at=now,
    )
