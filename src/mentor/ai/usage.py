"""Records every LLM call for the admin cost dashboard (D95).

`UsageHandler` is a LangChain callback attached to each Gemini chat model: when a call ends (or
fails) it stores one `AiCall` row with the model, token counts, latency and outcome. The model
call sites don't know the user, so the entry points of each feature bind `(user_id, feature)`
with `bind()`; the handler reads it from a context variable (each web request and each worker
task runs in its own asyncio task, so a binding never leaks into another one).

The row never holds prompts, replies or exception messages (D58): only the exception's class
name. It is written in its own short transaction, so it neither joins the caller's transaction
(and its advisory locks) nor can fail the AI call: any error here is logged and dropped.
Prices are not stored: the dashboard prices the tokens from the `AI_PRICES` setting when shown.
"""

import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.outputs import LLMResult
from sqlalchemy import Boolean, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from mentor.ai.errors import describe
from mentor.db import Base, get_sessionmaker
from mentor.models import created_at, uuid_pk

log = logging.getLogger(__name__)

UNKNOWN_FEATURE = "unknown"


class AiCall(Base):
    """One LLM call. `user_id` is set to NULL (not cascaded) when the account is deleted, so
    the cost history survives: the row holds no user content (D95)."""

    __tablename__ = "ai_calls"
    __table_args__ = (Index("ix_ai_calls_created_at", "created_at"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    feature: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(80))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Includes the thinking tokens, which Gemini bills as output.
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    thinking_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    ok: Mapped[bool] = mapped_column(Boolean)
    error_type: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = created_at()


@dataclass(frozen=True)
class UsageContext:
    user_id: uuid.UUID | None
    feature: str


_context: ContextVar[UsageContext | None] = ContextVar("ai_usage_context", default=None)


def bind(user_id: uuid.UUID | None, feature: str) -> None:
    """Attribute the AI calls made from here on, in this task, to `user_id` and `feature`."""
    _context.set(UsageContext(user_id, feature))


async def store_call(call: AiCall) -> None:
    async with get_sessionmaker()() as session:
        session.add(call)
        await session.commit()


def _tokens(response: LLMResult) -> tuple[int, int, int]:
    """(input, output, thinking) summed over the response's generations."""
    inp = out = thinking = 0
    for generations in response.generations:
        for generation in generations:
            message = getattr(generation, "message", None)
            usage: Any = getattr(message, "usage_metadata", None) or {}
            inp += int(usage.get("input_tokens") or 0)
            out += int(usage.get("output_tokens") or 0)
            thinking += int((usage.get("output_token_details") or {}).get("reasoning") or 0)
    return inp, out, thinking


class UsageHandler(AsyncCallbackHandler):
    """Attach to a chat model: `ChatGoogleGenerativeAI(callbacks=[UsageHandler(model=name)])`."""

    run_inline = True  # run in the caller's task, so the context variable is the caller's

    def __init__(self, model: str, store: Callable[[AiCall], Awaitable[None]] = store_call) -> None:
        self.model = model
        self._store = store
        self._started: dict[uuid.UUID, float] = {}

    async def on_chat_model_start(
        self, serialized: dict[str, Any], messages: Any, *, run_id: uuid.UUID, **kwargs: Any
    ) -> None:
        self._started[run_id] = time.monotonic()

    async def on_llm_start(
        self, serialized: dict[str, Any], prompts: Any, *, run_id: uuid.UUID, **kwargs: Any
    ) -> None:
        self._started[run_id] = time.monotonic()

    async def on_llm_end(self, response: LLMResult, *, run_id: uuid.UUID, **kwargs: Any) -> None:
        inp, out, thinking = _tokens(response)
        await self._finish(run_id, ok=True, tokens=(inp, out, thinking), error=None)

    async def on_llm_error(self, error: BaseException, *, run_id: uuid.UUID, **kwargs: Any) -> None:
        await self._finish(run_id, ok=False, tokens=(0, 0, 0), error=error)

    async def _finish(
        self,
        run_id: uuid.UUID,
        *,
        ok: bool,
        tokens: tuple[int, int, int],
        error: BaseException | None,
    ) -> None:
        started = self._started.pop(run_id, None)
        context = _context.get() or UsageContext(None, UNKNOWN_FEATURE)
        try:
            await self._store(
                AiCall(
                    user_id=context.user_id,
                    feature=context.feature[:40],
                    model=self.model[:80],
                    input_tokens=tokens[0],
                    output_tokens=tokens[1],
                    thinking_tokens=tokens[2],
                    latency_ms=int((time.monotonic() - started) * 1000) if started else 0,
                    ok=ok,
                    error_type=type(error).__name__[:80] if error is not None else None,
                )
            )
        except Exception as exc:  # recording must never break the AI call
            log.warning("could not record AI usage: %s", describe(exc))
