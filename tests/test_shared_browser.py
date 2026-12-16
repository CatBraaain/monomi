import asyncio
import json
import signal
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call

import pytest
from playwright.async_api import Browser, BrowserContext, Page
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from stealthserp import cli, serve
from stealthserp.browser import session
from stealthserp.fetch import rss
from stealthserp.fetch.types import BackendOutcome, RssNotFeedError

ENDPOINT = "ws://127.0.0.1:9379/test"
NEW_ENDPOINT = "ws://127.0.0.1:9379/restarted"
ARTICLE_URL = "https://example.com/article"
ARTICLE_HTML = (Path(__file__).parent / "fixtures/flow/article.html").read_text(encoding="utf-8")
DUCK_HTML = (
    '<article data-testid="result"><h2><a data-testid="result-title-a" '
    'href="https://example.com/duck">Result</a></h2></article>'
)


class FakeServer:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.ensure = AsyncMock(return_value=ENDPOINT)
        self.connect = AsyncMock()
        self.rss = AsyncMock(side_effect=RssNotFeedError())

    @asynccontextmanager
    async def slot(self) -> AsyncGenerator[None]:
        self.events.append("acquire")
        try:
            yield
        finally:
            self.events.append("release")

    async def ensure_server(self) -> str:
        self.events.append("ensure")
        return await self.ensure()

    async def start(self) -> Mock:
        driver = Mock(stop=AsyncMock(side_effect=lambda: self.events.append("stop driver")))
        driver.firefox.connect = self.connect
        return driver

    def browser(self, *contexts: Mock) -> Mock:
        browser = Mock(spec=Browser)
        browser.is_connected.return_value = True
        browser.new_context.side_effect = contexts
        browser.close.side_effect = lambda: self.events.append("disconnect")
        return browser

    def context(self, html: str = DUCK_HTML) -> Mock:
        context = Mock(spec=BrowserContext)
        page = Mock(spec=Page, url=ARTICLE_URL)
        page.goto.return_value = None
        page.content.return_value = html
        context.new_page.return_value = page
        context.close.side_effect = lambda: self.events.append("close context")
        return context


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> FakeServer:
    fake = FakeServer()
    monkeypatch.setattr(serve, "browser_slot", fake.slot)
    monkeypatch.setattr(serve, "ensure_server_async", fake.ensure_server)
    monkeypatch.setattr(session, "async_playwright", lambda: fake)
    monkeypatch.setattr(rss, "fetch_rss", fake.rss)
    return fake


def test_feed_fetch_skips_the_slot_and_server(server: FakeServer, capsys) -> None:
    server.rss.side_effect = None
    server.rss.return_value = BackendOutcome(body="Feed")
    assert cli.main(["fetch", ARTICLE_URL]) == 0
    assert capsys.readouterr().out == "Feed\n"
    assert server.events == []
    server.connect.assert_not_awaited()


def test_search_uses_a_fresh_context_but_the_same_connection_on_captcha(
    server: FakeServer, capsys
) -> None:
    first = server.context('<form id="challenge-form"></form>')
    second = server.context()
    server.connect.return_value = server.browser(first, second)
    assert cli.main(["search", "query", "--engine", "duckduckgo", "--json"]) == 0
    stdout, stderr = capsys.readouterr()
    assert json.loads(stdout)["fallbacks"] == [{"engine": "duckduckgo", "reason": "captcha"}]
    assert stderr == ""
    server.connect.assert_awaited_once_with(ENDPOINT)
    first.close.assert_awaited_once()
    second.close.assert_awaited_once()
    assert server.events == [
        "acquire",
        "ensure",
        "close context",
        "close context",
        "disconnect",
        "stop driver",
        "release",
    ]


@pytest.mark.parametrize("command", ["search", "fetch"])
def test_disconnect_rechecks_the_server_in_the_same_slot(
    command: str, server: FakeServer, capsys
) -> None:
    server.ensure.side_effect = [ENDPOINT, NEW_ENDPOINT]
    first = server.context()
    page = first.new_page.return_value
    if command == "search":
        args = ["search", "query", "--engine", "duckduckgo"]
        page.content.side_effect = PlaywrightError("Browser disconnected")
        second = server.context()
    else:
        args = ["fetch", ARTICLE_URL]
        page.goto.side_effect = PlaywrightError("Browser disconnected")
        second = server.context(ARTICLE_HTML)
    server.connect.side_effect = [server.browser(first), server.browser(second)]
    assert cli.main([*args, "--json"]) == 0
    stdout, stderr = capsys.readouterr()
    fallback = json.loads(stdout)["fallbacks"][-1]
    assert fallback.get("reason", fallback.get("error")) == "error: Browser disconnected"
    assert stderr == ""
    assert server.connect.await_args_list == [call(ENDPOINT), call(NEW_ENDPOINT)]
    assert server.events == [
        "acquire",
        "ensure",
        "close context",
        "disconnect",
        "stop driver",
        "ensure",
        "close context",
        "disconnect",
        "stop driver",
        "release",
    ]


@pytest.mark.parametrize(
    "failure,reason",
    [(serve.ServeError("server\nfailed"), "error: server failed"), (TimeoutError(), "timeout")],
)
def test_search_records_failed_server_restart_then_uses_next_engine(
    failure: Exception, reason: str, server: FakeServer, capsys
) -> None:
    server.ensure.side_effect = [ENDPOINT, failure, NEW_ENDPOINT]
    first = server.context()
    first.new_page.return_value.goto.side_effect = PlaywrightError("Connection closed")
    server.connect.side_effect = [server.browser(first), server.browser(server.context())]
    assert cli.main(["search", "query", "--json"]) == 0
    stdout, stderr = capsys.readouterr()
    response = json.loads(stdout)
    assert response["engine"] == "duckduckgo"
    assert response["fallbacks"] == [
        {"engine": "google", "reason": "error: Connection closed"},
        {"engine": "google", "reason": reason},
    ]
    assert stderr == ""
    assert server.ensure.await_count == 3
    assert server.events.count("acquire") == 1
    assert server.events[-1] == "release"


@pytest.mark.parametrize(
    "failure,reason",
    [
        (PlaywrightError("connection refused"), "error: connection refused"),
        (PlaywrightTimeoutError("timed out"), "timeout"),
    ],
)
def test_fetch_reports_last_failure_without_an_extra_retry(
    failure: Exception, reason: str, server: FakeServer, capsys
) -> None:
    first = server.context()
    first.new_page.return_value.goto.side_effect = PlaywrightError("Connection closed")
    server.connect.side_effect = [server.browser(first), failure]
    assert cli.main(["fetch", ARTICLE_URL]) == 1
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    assert stderr == f"Fetch failed: camoufox: {reason}\n"
    assert server.ensure.await_count == server.connect.await_count == 2
    assert server.events[-2:] == ["stop driver", "release"]


def test_slot_error_stops_fetch_before_server_start(
    server: FakeServer, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(serve, "browser_slot", Mock(side_effect=OSError("slot unavailable")))
    assert cli.main(["fetch", ARTICLE_URL]) == 1
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    assert "slot unavailable" in stderr
    assert "Fetch failed:" not in stderr
    assert server.events == []


def test_failed_initial_server_start_stops_search_before_attempts(
    server: FakeServer, capsys
) -> None:
    server.ensure.side_effect = serve.ServeError("startup failed")
    assert cli.main(["search", "query"]) == 1
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    assert len(stderr.splitlines()) == 1
    assert "startup failed" in stderr
    assert "Search failed:" not in stderr
    assert server.events == ["acquire", "ensure", "release"]


def test_failed_initial_connection_is_not_a_fetch_attempt(server: FakeServer, capsys) -> None:
    server.connect.side_effect = PlaywrightError(f"cannot connect\nto {ENDPOINT}")
    assert cli.main(["fetch", ARTICLE_URL]) == 1
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    assert len(stderr.splitlines()) == 1
    assert "cannot connect" in stderr
    assert ENDPOINT not in stderr
    assert "Fetch failed:" not in stderr
    assert server.events == ["acquire", "ensure", "stop driver", "release"]


@pytest.mark.parametrize("stage", ["driver", "connect"])
def test_initial_connection_timeout_releases_slot(
    stage: str, server: FakeServer, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def hang(*args) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(session, "_BROWSER_CONNECT_TIMEOUT_SEC", 0.01)
    if stage == "driver":
        monkeypatch.setattr(server, "start", hang)
    else:
        server.connect.side_effect = hang
    assert cli.main(["search", "query"]) == 1
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    assert "timeout" in stderr
    expected = ["acquire", "ensure"]
    if stage == "connect":
        expected.append("stop driver")
    assert server.events == [*expected, "release"]


@pytest.mark.parametrize("stage", ["ensure", "connect", "goto", "close"])
def test_signal_releases_resources_in_order(stage: str, server: FakeServer, capsys) -> None:
    async def interrupt(*args, **kwargs) -> None:
        signal.raise_signal(signal.SIGTERM)
        await asyncio.sleep(0.05)
        server.events.append("finished")

    context = server.context()
    server.connect.return_value = server.browser(context)
    expected = ["acquire", "ensure"]
    if stage == "ensure":
        server.ensure.side_effect = interrupt
    elif stage == "connect":
        server.connect.side_effect = interrupt
        expected.append("stop driver")
    elif stage == "goto":
        context.new_page.return_value.goto.side_effect = interrupt
        expected.extend(["close context", "disconnect", "stop driver"])
    else:
        context.close.side_effect = interrupt
        expected.extend(["finished", "disconnect", "stop driver"])
    assert cli.main(["search", "query", "--engine", "duckduckgo"]) == 143
    assert capsys.readouterr() == ("", "")
    assert server.events == [*expected, "release"]
