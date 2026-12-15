from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from mentor.auth.deps import DB, CurrentUser
from mentor.interview.store import checklist_progress, latest_interview
from mentor.web import templates

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
async def home(request: Request, user: CurrentUser, db: DB) -> HTMLResponse:
    interview = await latest_interview(db, user)
    response: HTMLResponse = templates.TemplateResponse(
        request,
        "home.html",
        {
            "active_nav": "home",
            "user": user,
            "progress": await checklist_progress(db, user),
            "interview_status": interview.status.value if interview else None,
        },
    )
    return response


@router.get("/favicon.ico", include_in_schema=False)
async def favicon() -> RedirectResponse:
    """Browsers and crawlers ask for this address by habit; the icon is the SVG (D103)."""
    return RedirectResponse("/static/favicon.svg", status_code=308)


@router.get("/robots.txt", include_in_schema=False, response_class=PlainTextResponse)
async def robots() -> str:
    """The app is behind a login; the public face is the landing page (D101, D103)."""
    return "User-agent: *\nDisallow: /\n"
