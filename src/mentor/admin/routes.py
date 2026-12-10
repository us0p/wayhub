import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from starlette.responses import Response

from mentor.admin import costs, health, queries
from mentor.auth.deps import DB, AdminUser
from mentor.quotas import service as quotas
from mentor.web import templates

router = APIRouter(prefix="/admin")


@router.get("", response_class=HTMLResponse)
async def overview(request: Request, admin: AdminUser, db: DB) -> Response:
    return templates.TemplateResponse(
        request,
        "admin/overview.html",
        {"active_nav": "admin", "admin_tab": "overview", "data": await queries.overview(db)},
    )


@router.get("/custos", response_class=HTMLResponse)
async def ai_costs(request: Request, admin: AdminUser, db: DB, dias: int = 30) -> Response:
    return templates.TemplateResponse(
        request,
        "admin/costs.html",
        {"active_nav": "admin", "admin_tab": "costs", "data": await costs.costs(db, dias)},
    )


@router.get("/erros", response_class=HTMLResponse)
async def errors(request: Request, admin: AdminUser, db: DB, dias: int = 30) -> Response:
    return templates.TemplateResponse(
        request,
        "admin/errors.html",
        {
            "active_nav": "admin",
            "admin_tab": "errors",
            "data": await health.errors_report(db, dias),
        },
    )


@router.get("/saude", response_class=HTMLResponse)
async def system_health(request: Request, admin: AdminUser, db: DB) -> Response:
    return templates.TemplateResponse(
        request,
        "admin/health.html",
        {"active_nav": "admin", "admin_tab": "health", "data": await health.health(db)},
    )


@router.get("/usuarios", response_class=HTMLResponse)
async def users(request: Request, admin: AdminUser, db: DB, q: str = "", page: int = 1) -> Response:
    return templates.TemplateResponse(
        request,
        "admin/users.html",
        {
            "active_nav": "admin",
            "admin_tab": "users",
            "data": await queries.users_page(db, query=q, page=page),
        },
    )


@router.get("/usuarios/{user_id}", response_class=HTMLResponse)
async def user_detail(request: Request, user_id: uuid.UUID, admin: AdminUser, db: DB) -> Response:
    detail = await queries.user_detail(db, user_id)
    if detail is None:
        raise HTTPException(status_code=404)
    return templates.TemplateResponse(
        request,
        "admin/user_detail.html",
        {
            "active_nav": "admin",
            "admin_tab": "users",
            "data": detail,
            "quotas": await quotas.summary(db, detail.user),
        },
    )
