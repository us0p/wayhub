import uuid
from collections.abc import Iterator

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mentor.auth.models import User
from mentor.settings import get_settings

from .helpers import login_and_consent

ADMIN = "boss@example.com"


@pytest.fixture
def admin_allowlist(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("ADMIN_EMAILS", f" {ADMIN.upper()} , other@example.com")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def test_anonymous_is_sent_to_login(client: AsyncClient) -> None:
    response = await client.get("/admin")

    assert response.status_code in (302, 303, 307)
    assert response.headers["location"].startswith("/entrar")


@pytest.mark.usefixtures("admin_allowlist")
async def test_free_user_gets_404_even_when_listed(client: AsyncClient) -> None:
    await login_and_consent(client, ADMIN, plan="free")

    for path in ("/admin", "/admin/usuarios", f"/admin/usuarios/{uuid.uuid4()}"):
        assert (await client.get(path)).status_code == 404


@pytest.mark.usefixtures("admin_allowlist")
async def test_admin_plan_outside_allowlist_gets_404(client: AsyncClient) -> None:
    await login_and_consent(client, "intruder@example.com", plan="admin")

    assert (await client.get("/admin")).status_code == 404


async def test_admin_plan_with_empty_allowlist_gets_404(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ADMIN_EMAILS", raising=False)
    get_settings.cache_clear()
    try:
        await login_and_consent(client, ADMIN, plan="admin")

        assert (await client.get("/admin")).status_code == 404  # fails closed
    finally:
        get_settings.cache_clear()


@pytest.mark.usefixtures("admin_allowlist")
async def test_admin_sees_overview_users_and_detail(client: AsyncClient, db: AsyncSession) -> None:
    await login_and_consent(client, ADMIN, plan="admin")

    overview = await client.get("/admin")
    assert overview.status_code == 200
    assert "Painel admin" in overview.text
    assert "Ativos em 7 dias" in overview.text

    listing = await client.get("/admin/usuarios", params={"q": "BOSS@"})
    assert listing.status_code == 200
    assert ADMIN in listing.text

    user = await db.scalar(select(User).where(User.email == ADMIN))
    assert user is not None
    detail = await client.get(f"/admin/usuarios/{user.id}")
    assert detail.status_code == 200
    assert ADMIN in detail.text
    assert "interview_turn" in detail.text  # quota kinds are listed
    assert "ilimitado" in detail.text

    assert (await client.get(f"/admin/usuarios/{uuid.uuid4()}")).status_code == 404


@pytest.mark.usefixtures("admin_allowlist")
async def test_user_search_treats_wildcards_literally(client: AsyncClient) -> None:
    await login_and_consent(client, ADMIN, plan="admin")

    listing = await client.get("/admin/usuarios", params={"q": "%"})

    assert listing.status_code == 200
    assert ADMIN not in listing.text  # "%" is not a match-everything pattern


@pytest.mark.usefixtures("admin_allowlist")
async def test_admin_link_only_for_admins(client: AsyncClient) -> None:
    await login_and_consent(client, ADMIN, plan="admin")
    assert 'href="/admin"' in (await client.get("/conta")).text

    client.cookies.clear()
    await login_and_consent(client, "free@example.com", plan="free")
    assert 'href="/admin"' not in (await client.get("/conta")).text


@pytest.mark.usefixtures("admin_allowlist")
async def test_admin_pages_have_no_inline_styles_or_scripts(client: AsyncClient) -> None:
    await login_and_consent(client, ADMIN, plan="admin")

    for path in ("/admin", "/admin/usuarios"):
        html = (await client.get(path)).text
        assert " style=" not in html
        assert "<script>" not in html
        assert " hx-on" not in html
