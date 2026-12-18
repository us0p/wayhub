"""The main menu's sliding pill and the home screen's numbered steps (D107)."""

from httpx import AsyncClient

from .helpers import login_and_consent


async def test_both_menus_mark_the_active_item_so_it_can_slide(client: AsyncClient) -> None:
    await login_and_consent(client)

    page = (await client.get("/")).text

    assert page.count('data-pill-nav="main"') == 1  # the top bar; the phone dock has its dot
    assert page.count("dock-dot-on") == 1
    assert page.count('aria-current="page"') == 2  # one in each menu, only one is on screen


async def test_home_numbers_the_steps_and_explains_the_progress_ring(
    client: AsyncClient,
) -> None:
    await login_and_consent(client)

    page = (await client.get("/")).text

    for step in "1234":
        assert f">{step}</span>" in page
    assert "do perfil" in page
    assert 'data-tip-on="dark"' in page  # the hint sits on the dark card, so it is the light one
    assert "Quanto da entrevista com a Mari já foi concluído" in page
