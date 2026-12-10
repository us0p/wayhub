"""Read-only aggregates for the admin dashboard (D94).

Everything here is counts, statuses and dates: no profile text, job titles or CV content, so the
dashboard shows how the product is used without exposing what users wrote (LGPD). "Last seen"
comes from `user_sessions.last_seen_at`, which is refreshed at most hourly.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mentor.auth.models import Plan, User, UserSession
from mentor.cv.models import CV
from mentor.fit.models import FitReport
from mentor.interview.models import Interview
from mentor.jobs.models import JobPosting

PAGE_SIZE = 50


@dataclass(frozen=True)
class Overview:
    users_total: int
    users_by_plan: dict[str, int]
    new_7d: int
    new_30d: int
    active_7d: int
    active_30d: int
    interviews: dict[str, int]
    jobs: dict[str, int]
    fit_reports: dict[str, int]
    cvs: dict[str, int]


@dataclass(frozen=True)
class UserRow:
    user: User
    last_seen: datetime | None


@dataclass(frozen=True)
class UserPage:
    rows: list[UserRow]
    total: int
    page: int
    pages: int
    query: str


@dataclass(frozen=True)
class UserDetail:
    user: User
    last_seen: datetime | None
    interviews: dict[str, int]
    jobs: dict[str, int]
    fit_reports: dict[str, int]
    cvs: dict[str, int]


def _status_key(value: Any) -> str:
    return str(getattr(value, "value", value))


async def _count_by_status(
    db: AsyncSession, status_column: Any, user_id: uuid.UUID | None = None
) -> dict[str, int]:
    query = select(status_column, func.count()).group_by(status_column)
    owner = status_column.class_.user_id
    if user_id is not None:
        query = query.where(owner == user_id)
    rows = await db.execute(query)
    return {_status_key(status): count for status, count in rows}


async def _active_since(db: AsyncSession, since: datetime) -> int:
    query = select(func.count(func.distinct(UserSession.user_id))).where(
        UserSession.last_seen_at >= since
    )
    return int(await db.scalar(query) or 0)


async def _new_since(db: AsyncSession, since: datetime) -> int:
    return int(await db.scalar(select(func.count()).where(User.created_at >= since)) or 0)


async def overview(db: AsyncSession, *, now: datetime | None = None) -> Overview:
    now = now or datetime.now(UTC)
    d7, d30 = now - timedelta(days=7), now - timedelta(days=30)
    plan_rows = await db.execute(select(User.plan, func.count()).group_by(User.plan))
    by_plan = {plan.value: 0 for plan in Plan}
    by_plan.update({_status_key(plan): count for plan, count in plan_rows})
    return Overview(
        users_total=sum(by_plan.values()),
        users_by_plan=by_plan,
        new_7d=await _new_since(db, d7),
        new_30d=await _new_since(db, d30),
        active_7d=await _active_since(db, d7),
        active_30d=await _active_since(db, d30),
        interviews=await _count_by_status(db, Interview.status),
        jobs=await _count_by_status(db, JobPosting.status),
        fit_reports=await _count_by_status(db, FitReport.status),
        cvs=await _count_by_status(db, CV.status),
    )


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def users_page(db: AsyncSession, *, query: str = "", page: int = 1) -> UserPage:
    query = query.strip()[:100]
    page = max(page, 1)
    seen = (
        select(UserSession.user_id, func.max(UserSession.last_seen_at).label("last_seen"))
        .group_by(UserSession.user_id)
        .subquery()
    )
    base = select(User, seen.c.last_seen).join(seen, seen.c.user_id == User.id, isouter=True)
    count = select(func.count()).select_from(User)
    if query:
        pattern = f"%{_escape_like(query)}%"
        match = User.email.ilike(pattern, escape="\\") | User.name.ilike(pattern, escape="\\")
        base, count = base.where(match), count.where(match)
    total = int(await db.scalar(count) or 0)
    pages = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)
    page = min(page, pages)
    rows = await db.execute(
        base.order_by(User.created_at.desc(), User.id)
        .limit(PAGE_SIZE)
        .offset((page - 1) * PAGE_SIZE)
    )
    return UserPage(
        rows=[UserRow(user=user, last_seen=last_seen) for user, last_seen in rows],
        total=total,
        page=page,
        pages=pages,
        query=query,
    )


async def user_detail(db: AsyncSession, user_id: uuid.UUID) -> UserDetail | None:
    user = await db.get(User, user_id)
    if user is None:
        return None
    last_seen = await db.scalar(
        select(func.max(UserSession.last_seen_at)).where(UserSession.user_id == user_id)
    )
    return UserDetail(
        user=user,
        last_seen=last_seen,
        interviews=await _count_by_status(db, Interview.status, user_id),
        jobs=await _count_by_status(db, JobPosting.status, user_id),
        fit_reports=await _count_by_status(db, FitReport.status, user_id),
        cvs=await _count_by_status(db, CV.status, user_id),
    )
