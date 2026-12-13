from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from mentor.admin import health, tasks
from mentor.ai.usage import AiCall
from mentor.app_errors import AppError
from mentor.settings import get_settings

from .helpers import login_and_consent

ADMIN = "boss@example.com"


@pytest.fixture
def admin_allowlist(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("ADMIN_EMAILS", ADMIN)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.usefixtures("admin_allowlist")
async def test_errors_page_groups_by_type_and_route(client: AsyncClient, db: AsyncSession) -> None:
    await login_and_consent(client, ADMIN, plan="admin")
    for _ in range(3):
        db.add(
            AppError(
                method="GET",
                route="/qa/{thing}",
                exc_type="QaTestError",
                location="QaTestError@qa.py:1",
            )
        )
    db.add(AiCall(feature="qa-feature", model="m", ok=False, error_type="QaTimeout"))
    await db.flush()

    page = await client.get("/admin/erros", params={"dias": 7})

    assert page.status_code == 200
    assert "QaTestError" in page.text and "/qa/{thing}" in page.text
    assert "QaTimeout" in page.text and "qa-feature" in page.text
    assert "<script>" not in page.text and 'style="' not in page.text  # CSP: nothing inline


@pytest.mark.usefixtures("admin_allowlist")
async def test_errors_and_health_pages_are_closed_to_other_users(client: AsyncClient) -> None:
    await login_and_consent(client, "free@example.com", plan="free")

    assert (await client.get("/admin/saude")).status_code == 404
    assert (await client.get("/admin/erros")).status_code == 404


@pytest.mark.usefixtures("admin_allowlist")
async def test_health_page_renders_for_admins(client: AsyncClient) -> None:
    await login_and_consent(client, ADMIN, plan="admin")

    page = await client.get("/admin/saude")

    assert page.status_code == 200
    assert "Banco de dados" in page.text and "Worker" in page.text
    assert "<script>" not in page.text and 'style="' not in page.text


async def test_worker_is_online_only_with_a_fresh_heartbeat(db: AsyncSession) -> None:
    await db.execute(text("INSERT INTO procrastinate_workers DEFAULT VALUES"))
    now = datetime.now(UTC)

    assert (await health.health(db, now=now)).worker.online is True
    later = now + health.WORKER_STALE_AFTER + timedelta(minutes=1)
    assert (await health.health(db, now=later)).worker.online is False


async def test_failed_tasks_are_counted_by_name(db: AsyncSession) -> None:
    await db.execute(
        text(
            "INSERT INTO procrastinate_jobs (queue_name, task_name, status) "
            "VALUES ('jobs', 'qa-failing-task', 'failed'), ('jobs', 'qa-failing-task', 'failed')"
        )
    )

    report = await health.health(db)

    assert report.queue.failed_by_task["qa-failing-task"] == 2
    assert report.queue.by_status["failed"] >= 2


async def test_a_waiting_task_older_than_the_limit_marks_the_queue_slow(db: AsyncSession) -> None:
    job_id = await db.scalar(
        text(
            "INSERT INTO procrastinate_jobs (queue_name, task_name, status) "
            "VALUES ('jobs', 'qa-waiting-task', 'todo') RETURNING id"
        )
    )
    await db.execute(
        text(
            "INSERT INTO procrastinate_events (job_id, type, at) "
            "VALUES (:id, 'deferred', now() - interval '20 minutes')"
        ),
        {"id": job_id},
    )

    report = await health.health(db)

    assert report.queue.slow is True
    assert "queue" in report.problems


async def test_errors_report_zero_fills_the_days_and_counts(db: AsyncSession) -> None:
    db.add(AppError(method="POST", route="/qa", exc_type="QaCountError", location="x"))
    await db.flush()

    report = await health.errors_report(db, 7)

    assert len(report.by_day) == 7
    assert report.by_day[-1].count >= 1
    assert any(g.exc_type == "QaCountError" for g in report.groups)
    assert (await health.errors_report(db, 3)).days == 30  # unknown period: the default


async def test_prune_drops_only_rows_past_the_retention_window(db: AsyncSession) -> None:
    now = datetime.now(UTC)
    old = now - timedelta(days=tasks.RETENTION_DAYS + 1)
    db.add_all(
        [
            AppError(method="GET", exc_type="QaOldError", location="x", created_at=old),
            AppError(method="GET", exc_type="QaNewError", location="x", created_at=now),
            AiCall(feature="qa-old", model="m", ok=True, created_at=old),
            AiCall(feature="qa-new", model="m", ok=True, created_at=now),
        ]
    )
    await db.flush()

    removed = await tasks.prune(db, now=now)

    assert removed["app_errors"] >= 1 and removed["ai_calls"] >= 1
    kept_errors = set(await db.scalars(select(AppError.exc_type)))
    kept_features = set(await db.scalars(select(AiCall.feature)))
    assert "QaOldError" not in kept_errors and "QaNewError" in kept_errors
    assert "qa-old" not in kept_features and "qa-new" in kept_features
