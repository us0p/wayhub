import uuid
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.outputs import ChatGeneration, ChatResult, LLMResult

from mentor.ai import usage
from mentor.ai.usage import AiCall, UsageHandler
from mentor.settings import ModelPrice


class Recorder:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[AiCall] = []
        self.fail = fail

    async def __call__(self, call: AiCall) -> None:
        if self.fail:
            raise RuntimeError("database is down")
        self.calls.append(call)


def _result(input_tokens: int, output_tokens: int, reasoning: int = 0) -> LLMResult:
    metadata = UsageMetadata(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
        output_token_details={"reasoning": reasoning},
    )
    message = AIMessage(content="private reply", usage_metadata=metadata)
    return LLMResult(generations=[[ChatGeneration(message=message)]])


@pytest.fixture(autouse=True)
def _clean_context() -> None:
    usage._context.set(None)


async def test_records_tokens_model_user_and_feature() -> None:
    recorder = Recorder()
    handler = UsageHandler(model="gemini-x", store=recorder)
    user_id, run_id = uuid.uuid4(), uuid.uuid4()
    usage.bind(user_id, "cv")

    await handler.on_chat_model_start({}, [], run_id=run_id)
    await handler.on_llm_end(_result(100, 40, reasoning=15), run_id=run_id)

    [call] = recorder.calls
    assert (call.user_id, call.feature, call.model) == (user_id, "cv", "gemini-x")
    assert (call.input_tokens, call.output_tokens, call.thinking_tokens) == (100, 40, 15)
    assert call.ok is True and call.error_type is None
    assert call.latency_ms >= 0


async def test_failure_stores_only_the_exception_class() -> None:
    recorder = Recorder()
    handler = UsageHandler(model="gemini-x", store=recorder)
    run_id = uuid.uuid4()

    await handler.on_chat_model_start({}, [], run_id=run_id)
    await handler.on_llm_error(ValueError("the user's secret words"), run_id=run_id)

    [call] = recorder.calls
    assert call.ok is False
    assert call.error_type == "ValueError"
    assert "secret" not in repr(call.__dict__)
    assert (call.input_tokens, call.output_tokens) == (0, 0)


async def test_unbound_calls_are_recorded_as_unknown() -> None:
    recorder = Recorder()
    handler = UsageHandler(model="gemini-x", store=recorder)

    await handler.on_llm_end(_result(1, 1), run_id=uuid.uuid4())

    [call] = recorder.calls
    assert call.user_id is None and call.feature == usage.UNKNOWN_FEATURE


async def test_a_storage_failure_never_raises() -> None:
    handler = UsageHandler(model="gemini-x", store=Recorder(fail=True))

    await handler.on_llm_end(_result(1, 1), run_id=uuid.uuid4())  # must not raise


async def test_binding_is_per_task() -> None:
    import asyncio

    seen: list[Any] = []

    async def other() -> None:
        seen.append(usage._context.get())

    usage.bind(uuid.uuid4(), "fit")
    await asyncio.create_task(other())  # a new task inherits a copy: it sees the binding
    usage._context.set(None)
    assert seen[0] is not None and seen[0].feature == "fit"
    assert usage._context.get() is None


def test_cost_uses_the_price_of_the_model_and_flags_unpriced_ones() -> None:
    from mentor.admin.costs import cost_of

    prices = {"m": ModelPrice(input=0.5, output=2.0)}

    assert cost_of(prices, "m", 1_000_000, 500_000) == (1.5, True)
    assert cost_of(prices, "other", 10, 10) == (0.0, False)
    assert cost_of(prices, "other", 0, 0) == (0.0, True)  # nothing to price


class _Model(BaseChatModel):
    """A LangChain chat model with Gemini-like usage metadata, to exercise the real callback
    manager (start/end/error events and the context variable) without any provider."""

    fail: bool = False

    @property
    def _llm_type(self) -> str:
        return "fake-usage"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        if self.fail:
            raise TimeoutError("slow provider with the user's words")
        message = AIMessage(
            content="private reply",
            usage_metadata=UsageMetadata(
                input_tokens=7,
                output_tokens=5,
                total_tokens=12,
                output_token_details={"reasoning": 2},
            ),
        )
        return ChatResult(generations=[ChatGeneration(message=message)])


async def test_works_attached_to_a_real_langchain_model() -> None:
    recorder = Recorder()
    model = _Model(callbacks=[UsageHandler(model="gemini-x", store=recorder)])
    user_id = uuid.uuid4()
    usage.bind(user_id, "fit")

    await model.ainvoke("hello")
    [chunk async for chunk in model.astream("hello again")]

    assert len(recorder.calls) == 2
    for call in recorder.calls:
        assert (call.user_id, call.feature, call.model) == (user_id, "fit", "gemini-x")
        assert (call.input_tokens, call.output_tokens, call.thinking_tokens) == (7, 5, 2)
        assert call.ok is True


async def test_a_failing_real_model_is_recorded_and_still_raises() -> None:
    recorder = Recorder()
    model = _Model(fail=True, callbacks=[UsageHandler(model="gemini-x", store=recorder)])
    usage.bind(uuid.uuid4(), "cv")

    with pytest.raises(TimeoutError):
        await model.ainvoke("hello")

    [call] = recorder.calls
    assert call.ok is False and call.error_type == "TimeoutError"
