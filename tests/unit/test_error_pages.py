"""Error pages for people, plain answers for programs (D103)."""

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from starlette.exceptions import HTTPException as StarletteHTTPException

from mentor import app_errors, error_pages

BROWSER = {"accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


async def test_a_wrong_address_shows_a_page_to_a_browser(anon_client: AsyncClient) -> None:
    response = await anon_client.get("/nao-existe", headers=BROWSER)

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert "Página não encontrada" in response.text
    assert 'href="/"' in response.text  # the way back
    assert "Not Found" not in response.text  # nothing of the framework's own wording


async def test_a_program_keeps_the_json_answer(anon_client: AsyncClient) -> None:
    response = await anon_client.get("/nao-existe", headers={"accept": "application/json"})

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


async def test_an_htmx_request_keeps_the_plain_answer(anon_client: AsyncClient) -> None:
    """htmx sends the browser's Accept too; swapping a whole page into a fragment would be wrong."""
    response = await anon_client.get("/nao-existe", headers=BROWSER | {"hx-request": "true"})

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")


async def test_a_page_error_still_carries_the_security_headers(anon_client: AsyncClient) -> None:
    response = await anon_client.get("/nao-existe", headers=BROWSER)

    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-frame-options"] == "DENY"


async def test_the_error_page_is_not_indexed_and_has_no_menu(anon_client: AsyncClient) -> None:
    html = (await anon_client.get("/nao-existe", headers=BROWSER)).text

    assert 'name="robots" content="noindex, nofollow"' in html
    assert "<nav" not in html  # no menu: it may be shown to someone who is not signed in


async def test_forbidden_and_method_not_allowed_get_their_own_text() -> None:
    app = FastAPI()
    app.add_exception_handler(StarletteHTTPException, error_pages.http_error)

    @app.get("/proibido")
    async def forbidden() -> None:
        raise HTTPException(status_code=403)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        forbidden_page = await client.get("/proibido", headers=BROWSER)
        wrong_method = await client.post("/proibido", headers=BROWSER)

    assert forbidden_page.status_code == 403 and "Acesso negado" in forbidden_page.text
    assert wrong_method.status_code == 405
    assert "Essa ação não é permitida aqui" in wrong_method.text


async def test_other_statuses_are_left_to_their_own_handlers() -> None:
    """A 400 or 429 carries a message the caller needs; only 403, 404 and 405 become pages."""
    app = FastAPI()
    app.add_exception_handler(StarletteHTTPException, error_pages.http_error)

    @app.get("/ruim")
    async def bad() -> None:
        raise HTTPException(status_code=400, detail="campo inválido")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/ruim", headers=BROWSER)

    assert response.status_code == 400
    assert response.json() == {"detail": "campo inválido"}


async def test_a_server_error_shows_a_page_without_saying_what_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def nothing(_: app_errors.AppError) -> None:
        return None

    monkeypatch.setattr(app_errors, "store_error", nothing)
    app = FastAPI()
    app.add_exception_handler(Exception, app_errors.handle)

    @app.get("/boom")
    async def boom() -> None:
        raise ValueError("the user's private words")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        page = await client.get("/boom", headers=BROWSER)
        plain = await client.get("/boom", headers={"accept": "application/json"})

    assert page.status_code == 500 and "Algo deu errado do nosso lado" in page.text
    assert "private words" not in page.text and "ValueError" not in page.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert plain.status_code == 500 and plain.text == "Internal Server Error"


async def test_the_500_page_falls_back_to_plain_text_if_it_cannot_be_drawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("the template is broken")

    monkeypatch.setattr(error_pages, "_page", broken)
    app = FastAPI()
    app.add_exception_handler(Exception, app_errors.handle)

    @app.get("/boom")
    async def boom() -> None:
        raise ValueError("x")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/boom", headers=BROWSER)

    assert response.status_code == 500 and response.text == "Internal Server Error"
