"""How `fetch.render` launches the headless Chromium (D104, F-05): through the checking proxy,
with no WebSocket, no name resolution of its own and none of the worker's secrets. The browser
is a fake that records its launch arguments; nothing is started."""

import sys
import types
from typing import Any

import pytest

from mentor.jobs import fetch

SECRETS = {
    "DATABASE_URL": "postgresql://mentor:hunter2@db/mentor",
    "SECRET_KEY": "s3cr3t",
    "GOOGLE_API_KEY": "key",
    "POSTGRES_PASSWORD": "hunter2",
}


class FakePage:
    async def goto(self, url: str, **_: Any) -> None:
        self.url = url

    async def wait_for_timeout(self, _: int) -> None:
        return None

    async def content(self) -> str:
        return "<html>rendered</html>"


class FakeContext:
    def __init__(self) -> None:
        self.routes: list[str] = []
        self.web_socket_routes: list[tuple[str, Any]] = []

    async def route(self, pattern: str, _: Any) -> None:
        self.routes.append(pattern)

    async def route_web_socket(self, pattern: str, handler: Any) -> None:
        self.web_socket_routes.append((pattern, handler))

    async def new_page(self) -> FakePage:
        return FakePage()


class FakeBrowser:
    def __init__(self) -> None:
        self.context = FakeContext()
        self.closed = False

    async def new_context(self, **_: Any) -> FakeContext:
        return self.context

    async def close(self) -> None:
        self.closed = True


class FakeChromium:
    def __init__(self) -> None:
        self.launched: dict[str, Any] = {}
        self.browser = FakeBrowser()

    async def launch(self, **kwargs: Any) -> FakeBrowser:
        self.launched = kwargs
        return self.browser


class FakePlaywright:
    def __init__(self) -> None:
        self.chromium = FakeChromium()

    async def __aenter__(self) -> "FakePlaywright":
        return self

    async def __aexit__(self, *_: object) -> None:
        return None


@pytest.fixture
def playwright(monkeypatch: pytest.MonkeyPatch) -> FakePlaywright:
    fake = FakePlaywright()
    module = types.ModuleType("playwright.async_api")
    module.async_playwright = lambda: fake  # type: ignore[attr-defined]
    module.Route = object  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright.async_api", module)
    return fake


async def no_resolver(host: str, port: int) -> list[str]:
    raise OSError


async def test_the_browser_gets_the_proxy_no_dns_of_its_own_and_a_short_environment(
    playwright: FakePlaywright, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)

    html = await fetch.render("https://jobs.example.com/vaga", no_resolver)

    launched = playwright.chromium.launched
    assert html == "<html>rendered</html>"
    assert launched["proxy"]["server"].startswith("http://127.0.0.1:")
    assert launched["proxy"]["bypass"] == "<-loopback>"  # even 127.0.0.1 goes through the proxy
    assert "--disable-quic" in launched["args"]
    assert any("MAP * ~NOTFOUND" in arg for arg in launched["args"])
    assert not set(SECRETS) & set(launched["env"]) and "hunter2" not in str(launched["env"])
    assert playwright.chromium.browser.closed


async def test_every_web_socket_the_page_opens_is_closed(playwright: FakePlaywright) -> None:
    await fetch.render("https://jobs.example.com/vaga", no_resolver)

    [(pattern, handler)] = playwright.chromium.browser.context.web_socket_routes
    closed: list[bool] = []

    class Socket:
        async def close(self) -> None:
            closed.append(True)

    await handler(Socket())

    assert pattern == "**/*" and closed == [True]


def test_the_browser_environment_is_a_short_list(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("HOME", "/home/app")

    env = fetch._browser_env()

    assert env["PATH"] == "/usr/bin" and env["HOME"] == "/home/app" and env["LANG"] == "C.UTF-8"
    assert set(env) <= {"LANG", *fetch.BROWSER_ENV_KEEP}


async def test_a_launch_that_fails_falls_back_to_the_manual_path(
    playwright: FakePlaywright,
) -> None:
    async def broken(**_: Any) -> FakeBrowser:
        raise RuntimeError("no browser installed")

    playwright.chromium.launch = broken  # type: ignore[method-assign]

    assert await fetch.render("https://jobs.example.com/vaga", no_resolver) is None
