from collections.abc import Iterator

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from mentor.ai.usage import AiCall
from mentor.auth.models import User
from mentor.settings import get_settings

from .helpers import login_and_consent

ADMIN = "boss@example.com"
MODEL = "test-model-xyz"


@pytest.fixture
def admin_with_prices(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("ADMIN_EMAILS", ADMIN)
    monkeypatch.setenv("AI_PRICES", f'{{"{MODEL}": {{"input": 1.0, "output": 2.0}}}}')
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.usefixtures("admin_with_prices")
async def test_costs_page_prices_tokens_per_model(client: AsyncClient, db: AsyncSession) -> None:
    await login_and_consent(client, ADMIN, plan="admin")
    admin = await db.scalar(select(User).where(User.email == ADMIN))
    assert admin is not None
    db.add_all(
        [
            AiCall(
                user_id=admin.id,
                feature="test-feature",
                model=MODEL,
                input_tokens=1_000_000,
                output_tokens=500_000,
                thinking_tokens=100_000,
                latency_ms=1200,
                ok=True,
            ),
            AiCall(
                user_id=admin.id,
                feature="test-feature",
                model=MODEL,
                ok=False,
                error_type="TimeoutError",
                latency_ms=800,
            ),
        ]
    )
    await db.flush()

    page = await client.get("/admin/custos", params={"dias": 7})

    assert page.status_code == 200
    assert "test-feature" in page.text and MODEL in page.text
    assert "US$ 2,00" in page.text  # 1M input x 1.0 + 0.5M output x 2.0 per million
    assert "1.000.000 / 500.000" in page.text
    assert ADMIN in page.text  # top users


@pytest.mark.usefixtures("admin_with_prices")
async def test_costs_chart_carries_what_the_bubble_shows(
    client: AsyncClient, db: AsyncSession
) -> None:
    """D105: each day's figures ride on its bar, so the bubble needs no request."""
    await login_and_consent(client, ADMIN, plan="admin")
    db.add(
        AiCall(
            feature="chart-feature",
            model=MODEL,
            input_tokens=1_000_000,
            output_tokens=500_000,
            thinking_tokens=100_000,
            ok=False,
            error_type="TimeoutError",
        )
    )
    await db.flush()

    page = await client.get("/admin/custos", params={"dias": 7})

    assert page.status_code == 200
    html = page.text
    assert html.count('class="hit"') == 7  # one hover target per day, the whole period
    assert 'data-text="1.500.000"' in html  # the day that spent tokens, formatted as shown
    assert "1.000.000" in html and "100.000" in html  # input and thinking rows of the bubble
    assert "US$ 2,00" in html  # the day's cost
    assert "<title>" in html  # the no-JavaScript fallback stays on every bar
    assert "data-chart-tip" in html and 'role="group"' in html  # the bubble and its keyboard group


@pytest.mark.usefixtures("admin_with_prices")
async def test_costs_chart_with_no_usage_shows_zero_axis(client: AsyncClient) -> None:
    await login_and_consent(client, ADMIN, plan="admin")

    html = (await client.get("/admin/custos", params={"dias": 7})).text

    assert html.count('class="hit"') == 7
    assert 'data-peak="1"' in html  # bars scale against 1, never divide by zero
    assert ">1</span>" not in html  # but the axis does not claim a peak of 1


@pytest.mark.usefixtures("admin_with_prices")
async def test_pickers_mark_their_pill_so_it_can_slide(client: AsyncClient) -> None:
    """D106: the period picker and the section tabs name their current link for the slide."""
    await login_and_consent(client, ADMIN, plan="admin")

    html = (await client.get("/admin/custos", params={"dias": 30})).text

    assert 'data-pill-nav="period"' in html and 'data-pill-nav="tabs"' in html
    assert 'aria-current="page"' in html  # the pill is the current link of each picker
    assert html.count("data-period-body") == 1  # one block, swapped in place


@pytest.mark.usefixtures("admin_with_prices")
async def test_unpriced_model_marks_the_total_incomplete(
    client: AsyncClient, db: AsyncSession
) -> None:
    await login_and_consent(client, ADMIN, plan="admin")
    db.add(
        AiCall(
            feature="unpriced-feature",
            model="no-price-model",
            input_tokens=10,
            output_tokens=10,
            ok=True,
        )
    )
    await db.flush()

    page = await client.get("/admin/custos")

    assert "no-price-model" in page.text
    assert "US$ 0,00*" in page.text


async def test_costs_page_without_prices_shows_tokens_only(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ADMIN_EMAILS", ADMIN)
    monkeypatch.delenv("AI_PRICES", raising=False)
    get_settings.cache_clear()
    try:
        await login_and_consent(client, ADMIN, plan="admin")

        page = await client.get("/admin/custos", params={"dias": "abc"})

        assert page.status_code == 422  # not a number
        page = await client.get("/admin/custos", params={"dias": 3})
        assert page.status_code == 200  # an unknown period falls back to the default
        assert "Sem preços configurados" in page.text
    finally:
        get_settings.cache_clear()


@pytest.mark.usefixtures("admin_with_prices")
async def test_costs_page_explains_its_terms_and_marks_the_chosen_period(
    client: AsyncClient,
) -> None:
    await login_and_consent(client, ADMIN, plan="admin")

    page = (await client.get("/admin/custos?dias=7")).text

    # Each figure carries a tooltip, so a reader who does not know what a token is can find out.
    assert page.count('class="tip"') >= 8
    assert 'data-tip="Texto enviado ao modelo' in page
    # The picked period is the current page of the segmented control.
    assert 'aria-current="page"' in page
    assert page.index("7 dias") < page.index("30 dias")


@pytest.mark.usefixtures("admin_with_prices")
async def test_costs_page_is_admin_only(client: AsyncClient) -> None:
    await login_and_consent(client, "free@example.com", plan="free")

    assert (await client.get("/admin/custos")).status_code == 404


async def test_ai_call_history_survives_account_deletion(db: AsyncSession) -> None:
    user = User(google_sub="dev:gone@example.com", email="gone@example.com", name="Gone")
    db.add(user)
    await db.flush()
    call = AiCall(user_id=user.id, feature="cv", model=MODEL, ok=True)
    db.add(call)
    await db.flush()
    call_id = call.id

    await db.execute(delete(User).where(User.id == user.id))
    await db.flush()
    db.expire_all()

    kept = await db.get(AiCall, call_id)
    assert kept is not None and kept.user_id is None
