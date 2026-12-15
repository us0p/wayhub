import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.requests import Request

from mentor.i18n import gettext_, ngettext_

WEB_DIR = Path(__file__).parent
STATIC_DIR = WEB_DIR / "static"

_env = Environment(
    loader=FileSystemLoader(WEB_DIR / "templates"),
    autoescape=select_autoescape(),
    extensions=["jinja2.ext.i18n"],
)
_env.install_gettext_callables(gettext_, ngettext_, newstyle=True)  # type: ignore[attr-defined]

LOCAL_TZ = ZoneInfo("America/Sao_Paulo")  # the users' (D39)

_asset_hashes: dict[tuple[str, int, int], str] = {}


def asset(path: str) -> str:
    """`/static/<path>?v=<hash of the file>`: the URL changes when the file does, so the browser
    may keep it for a year (`security.py`) and a deploy still shows the new file at once. The key
    holds the file's mtime and size, so a rebuilt CSS in development is noticed without restart."""
    file = STATIC_DIR / path
    try:
        stat = file.stat()
    except (
        FileNotFoundError
    ):  # e.g. css/app.css before the first Tailwind build (tests, a fresh clone)
        return f"/static/{path}"
    key = (path, stat.st_mtime_ns, stat.st_size)
    if key not in _asset_hashes:
        _asset_hashes[key] = hashlib.sha256(file.read_bytes()).hexdigest()[:10]
    return f"/static/{path}?v={_asset_hashes[key]}"


_env.globals["asset"] = asset


def _local_date(value: datetime) -> str:
    return value.astimezone(LOCAL_TZ).strftime("%d/%m/%Y")


_env.filters["local_date"] = _local_date


def _thousands(value: int) -> str:
    """12345 → "12.345", the pt-BR way."""
    return f"{value:,}".replace(",", ".")


_env.filters["thousands"] = _thousands


def _local_datetime(value: datetime) -> str:
    return value.astimezone(LOCAL_TZ).strftime("%d/%m/%Y %H:%M")


_env.filters["local_datetime"] = _local_datetime


def _request_context(request: Request) -> dict[str, Any]:
    """Available in every template: the signed-in user and the CSRF token for htmx."""
    from mentor.auth.deps import is_admin
    from mentor.auth.sessions import csrf_token_for

    token: str | None = getattr(request.state, "session_token", None)
    user = getattr(request.state, "user", None)
    return {
        "current_user": user,
        "csrf_token": csrf_token_for(token) if token else None,
        "is_admin": is_admin(user),  # shows the Admin link (D94)
    }


templates = Jinja2Templates(env=_env, context_processors=[_request_context])
