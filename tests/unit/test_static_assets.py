"""Self-hosted font, favicon, robots and the cache of static files (D102, D103)."""

import re
from pathlib import Path

from httpx import AsyncClient

from mentor.web import STATIC_DIR, asset

IMMUTABLE_CACHE = "public, max-age=31536000, immutable"


async def test_no_page_asks_google_for_a_font(anon_client: AsyncClient) -> None:
    response = await anon_client.get("/entrar")
    html = response.text
    csp = response.headers["content-security-policy"]

    assert "fonts.googleapis.com" not in html and "fonts.gstatic.com" not in html
    assert "style-src 'self';" in csp  # nothing third-party
    assert "font-src 'self';" in csp


async def test_the_font_files_exist_and_are_woff2() -> None:
    for weight in (400, 500, 600, 700):
        assert (STATIC_DIR / "fonts" / f"poppins-{weight}.woff2").read_bytes()[:4] == b"wOF2"
    assert "SIL OPEN FONT LICENSE" in (STATIC_DIR / "fonts" / "OFL.txt").read_text().upper()


def test_the_stylesheet_source_declares_the_four_weights_from_our_own_files() -> None:
    css = (STATIC_DIR / "css" / "input.css").read_text(encoding="utf-8")

    assert "googleapis" not in css
    for weight in (400, 500, 600, 700):
        assert f"../fonts/poppins-{weight}.woff2" in css


def test_asset_urls_change_with_the_file(tmp_path: Path) -> None:
    url = asset("js/app.js")
    assert re.fullmatch(r"/static/js/app\.js\?v=[0-9a-f]{10}", url)
    assert asset("js/app.js") == url  # stable while the file is the same
    assert asset("css/nao-existe.css") == "/static/css/nao-existe.css"  # e.g. before the CSS build


async def test_versioned_and_font_files_are_kept_for_a_year(anon_client: AsyncClient) -> None:
    versioned = await anon_client.get(asset("js/app.js"))
    font = await anon_client.get("/static/fonts/poppins-400.woff2")
    unversioned = await anon_client.get("/static/js/app.js")

    assert versioned.headers["cache-control"] == IMMUTABLE_CACHE
    assert font.headers["cache-control"] == IMMUTABLE_CACHE
    assert unversioned.headers["cache-control"] == "public, max-age=0, must-revalidate"


async def test_pages_link_the_versioned_script(anon_client: AsyncClient) -> None:
    html = (await anon_client.get("/entrar")).text

    assert re.search(r'src="/static/js/app\.js\?v=[0-9a-f]{10}"', html)
    assert 'rel="icon" href="/static/favicon.svg?v=' in html


async def test_pages_have_a_description_and_ask_not_to_be_indexed(anon_client: AsyncClient) -> None:
    html = (await anon_client.get("/entrar")).text

    assert '<meta name="description" content="Mentor:' in html
    assert '<meta name="robots" content="noindex, nofollow">' in html


async def test_favicon_ico_points_to_the_svg(anon_client: AsyncClient) -> None:
    response = await anon_client.get("/favicon.ico")

    assert response.status_code == 308
    assert response.headers["location"] == "/static/favicon.svg"
    assert (STATIC_DIR / "favicon.svg").read_text().startswith("<svg")


async def test_robots_txt_keeps_crawlers_out_of_the_app(anon_client: AsyncClient) -> None:
    response = await anon_client.get("/robots.txt")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert response.text == "User-agent: *\nDisallow: /\n"
