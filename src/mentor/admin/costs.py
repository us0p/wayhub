"""AI cost aggregates for the admin dashboard (D95).

Tokens come from `ai_calls`; money is computed here from the `AI_PRICES` setting, never stored,
so changing a price re-prices the whole history. A model with no price counts as zero cost and
marks the figure incomplete (`complete=False`), so the page never shows a made-up total.
Voice is shown as minutes only: speech is billed per second, not per token.
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mentor.ai.usage import AiCall
from mentor.auth.models import User
from mentor.quotas.models import QuotaKind, UsageEvent
from mentor.settings import ModelPrice, get_settings

PERIODS = (7, 30, 90)
DEFAULT_PERIOD = 30
TOP_USERS = 10
LOCAL_TZ = ZoneInfo("America/Sao_Paulo")  # the users' (D39): days are counted in their time


@dataclass(frozen=True)
class CostRow:
    key: str
    calls: int = 0
    failed: int = 0
    input_tokens: int = 0
    output_tokens: int = 0  # includes thinking
    thinking_tokens: int = 0
    latency_ms_total: int = 0
    cost: float = 0.0  # USD, only for models with a price
    complete: bool = True  # False if some tokens had no price to count

    @property
    def avg_latency_ms(self) -> int:
        return self.latency_ms_total // self.calls if self.calls else 0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def plus(self, other: "CostRow") -> "CostRow":
        return CostRow(
            key=self.key,
            calls=self.calls + other.calls,
            failed=self.failed + other.failed,
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            thinking_tokens=self.thinking_tokens + other.thinking_tokens,
            latency_ms_total=self.latency_ms_total + other.latency_ms_total,
            cost=self.cost + other.cost,
            complete=self.complete and other.complete,
        )


@dataclass(frozen=True)
class UserCost:
    row: CostRow
    user_id: uuid.UUID | None
    email: str | None


@dataclass(frozen=True)
class Costs:
    days: int
    total: CostRow
    by_feature: list[CostRow]
    by_model: list[CostRow]
    by_day: list[CostRow]
    top_users: list[UserCost]
    voice_minutes: int
    prices_set: bool
    periods: tuple[int, ...] = field(default=PERIODS)


def cost_of(
    prices: dict[str, ModelPrice], model: str, input_tokens: int, output_tokens: int
) -> tuple[float, bool]:
    """(USD for these tokens, whether the model has a price)."""
    price = prices.get(model)
    if price is None:
        return 0.0, input_tokens + output_tokens == 0
    return (input_tokens * price.input + output_tokens * price.output) / 1_000_000, True


def period_start(days: int, now: datetime | None = None) -> datetime:
    """Midnight (São Paulo) of the first of the last `days` days, as UTC."""
    today = (now or datetime.now(UTC)).astimezone(LOCAL_TZ).date()
    first = today - timedelta(days=days - 1)
    return datetime.combine(first, time.min, tzinfo=LOCAL_TZ).astimezone(UTC)


async def _grouped(
    db: AsyncSession, since: datetime, dim: Any, prices: dict[str, ModelPrice]
) -> dict[Any, CostRow]:
    """One `CostRow` per value of `dim`, models priced separately and then summed."""
    query = (
        select(
            dim,
            AiCall.model,
            func.count(),
            func.count().filter(AiCall.ok.is_(False)),
            func.sum(AiCall.input_tokens),
            func.sum(AiCall.output_tokens),
            func.sum(AiCall.thinking_tokens),
            func.sum(AiCall.latency_ms),
        )
        .where(AiCall.created_at >= since)
        .group_by(dim, AiCall.model)
    )
    grouped: dict[Any, CostRow] = {}
    for key, model, calls, failed, inp, out, thinking, latency in await db.execute(query):
        cost, priced = cost_of(prices, model, int(inp), int(out))
        row = CostRow(
            key=str(key),
            calls=calls,
            failed=failed,
            input_tokens=int(inp),
            output_tokens=int(out),
            thinking_tokens=int(thinking),
            latency_ms_total=int(latency),
            cost=cost,
            complete=priced,
        )
        grouped[key] = grouped[key].plus(row) if key in grouped else row
    return grouped


def _by_model_row(rows: dict[Any, CostRow]) -> list[CostRow]:
    return sorted(rows.values(), key=lambda r: (-r.tokens, r.key))


async def costs(
    db: AsyncSession, days: int = DEFAULT_PERIOD, *, now: datetime | None = None
) -> Costs:
    days = days if days in PERIODS else DEFAULT_PERIOD
    prices = get_settings().ai_prices
    since = period_start(days, now)

    by_feature = _by_model_row(await _grouped(db, since, AiCall.feature, prices))
    by_model = _by_model_row(await _grouped(db, since, AiCall.model, prices))

    day_expr = func.date(func.timezone("America/Sao_Paulo", AiCall.created_at))
    day_rows = await _grouped(db, since, day_expr, prices)
    today = (now or datetime.now(UTC)).astimezone(LOCAL_TZ).date()
    by_day = []
    for offset in range(days - 1, -1, -1):
        day: date = today - timedelta(days=offset)
        by_day.append(day_rows.get(day) or CostRow(key=day.isoformat()))

    user_rows = await _grouped(db, since, AiCall.user_id, prices)
    ranked = sorted(user_rows.items(), key=lambda kv: (-kv[1].cost, -kv[1].tokens))[:TOP_USERS]
    emails = {
        user_id: email
        for user_id, email in await db.execute(
            select(User.id, User.email).where(User.id.in_([k for k, _ in ranked if k is not None]))
        )
    }
    top_users = [UserCost(row=row, user_id=key, email=emails.get(key)) for key, row in ranked]

    total = CostRow(key="total")
    for row in by_model:
        total = total.plus(row)

    voice_seconds = await db.scalar(
        select(func.coalesce(func.sum(UsageEvent.amount), 0)).where(
            UsageEvent.kind == QuotaKind.VOICE_SECONDS, UsageEvent.created_at >= since
        )
    )
    return Costs(
        days=days,
        total=total,
        by_feature=by_feature,
        by_model=by_model,
        by_day=by_day,
        top_users=top_users,
        voice_minutes=int(voice_seconds or 0) // 60,
        prices_set=bool(prices),
    )
