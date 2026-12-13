import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from mentor import app_errors
from mentor.app_errors import AppError


class Recorder:
    def __init__(self, *, fail: bool = False) -> None:
        self.rows: list[AppError] = []
        self.fail = fail

    async def __call__(self, error: AppError) -> None:
        if self.fail:
            raise RuntimeError("database is down")
        self.rows.append(error)


def _app() -> FastAPI:
    app = FastAPI()
    app.add_exception_handler(Exception, app_errors.handle)

    @app.get("/boom/{item}")
    async def boom(item: str) -> None:
        raise ValueError("the user's private words")

    return app


async def _get(path: str) -> int:
    transport = ASGITransport(app=_app(), raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return (await client.get(path)).status_code


async def test_an_unhandled_error_is_recorded_without_its_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = Recorder()
    monkeypatch.setattr(app_errors, "store_error", recorder)

    status = await _get("/boom/secret-id-123")

    assert status == 500
    [row] = recorder.rows
    assert (row.method, row.exc_type) == ("GET", "ValueError")
    assert row.route == "/boom/{item}"  # the pattern, never the real URL
    assert "ValueError" in row.location
    dump = repr(row.__dict__)
    assert "private words" not in dump and "secret-id-123" not in dump


async def test_a_failure_to_record_never_changes_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_errors, "store_error", Recorder(fail=True))

    assert await _get("/boom/1") == 500
