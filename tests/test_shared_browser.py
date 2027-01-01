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

from monomi import cli, serve
from monomi.browser import session
from monomi.fetch.types import BackendOutcome

ENDPOINT = "ws://127.0.0.1:9379/test"
NEW_ENDPOINT = "ws://127.0.0.1:9379/restarted"
ARTICLE_URL = "https://example.com/article"
ARTICLE_HTML = (Path(__file__).parent / "fixtures/flow/article.html").read_text(encoding="utf-8")
ENGINES = ["google", "startpage", "duckduckgo", "bing", "brave"]
SEARCH_HTML = """
<div class="tF2Cxc" data-hveid="1" data-ved="2">
  <a href="https://example.com/"><h3>Google</h3></a>
</div>
<div class="w-gl"><div class="result">
  <a class="result-title result-link" href="https://example.com/">Startpage</a>
</div></div>
<article data-testid="result">
  <h2><a data-testid="result-title-a" href="https://example.com/">Duck</a></h2>
</article>
<ol id="b_results"><li class="b_algo">
  <h2><a href="https://example.com/">Bing</a></h2>
</li></ol>
<div class="snippet" data-type="web">
  <a href="https://example.com/"><span class="search-snippet-title">Brave</span></a>
</div>
"""


class FakeServer:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.ensure = AsyncMock(return_value=ENDPOINT)
        self.connect = AsyncMock()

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

    def context(self, html: str = SEARCH_HTML) -> Mock:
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
    return fake


@pytest.mark.parametrize("server_fails", [False, True])
async def test_driver_starts_while_waiting_for_the_server(
    server: FakeServer, monkeypatch: pytest.MonkeyPatch, server_fails: bool
) -> None:
    driver_ready = asyncio.Event()
    start = server.start

    async def start_driver() -> Mock:
        assert server.events == ["acquire", "ensure"]
        driver = await start()
        driver_ready.set()
        return driver

    async def ensure() -> str:
        await asyncio.wait_for(driver_ready.wait(), 1)
        server.connect.assert_not_awaited()
        if server_fails:
            raise serve.ServeError("startup failed")
        return ENDPOINT

    monkeypatch.setattr(server, "start", start_driver)
    server.ensure.side_effect = ensure
    server.connect.return_value = server.browser()
    client = session.SharedBrowserSession()
    try:
        if server_fails:
            with pytest.raises(session.BrowserLaunchError, match="startup failed"):
                await client.ensure_started()
            server.connect.assert_not_awaited()
        else:
            await client.ensure_started()
            server.connect.assert_awaited_once_with(ENDPOINT)
    finally:
        await client.close()
    assert server.events.count("stop driver") == 1
    assert server.events[-2:] == ["stop driver", "release"]


async def test_driver_failure_cancels_server_start_and_waits_for_cleanup(
    server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def ensure() -> str:
        try:
            await asyncio.Event().wait()
            return ENDPOINT
        finally:
            server.events.append("server cleanup")

    server.ensure.side_effect = ensure
    monkeypatch.setattr(server, "start", AsyncMock(side_effect=PlaywrightError("driver failed")))
    client = session.SharedBrowserSession()
    try:
        with pytest.raises(session.BrowserLaunchError, match="driver failed"):
            await asyncio.wait_for(client.ensure_started(), 1)
    finally:
        await client.close()
    server.connect.assert_not_awaited()
    assert server.events == ["acquire", "ensure", "server cleanup", "release"]


def test_api_fetch_skips_the_slot_and_server(
    server: FakeServer, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = AsyncMock(return_value=BackendOutcome(body="Article"))
    monkeypatch.setattr("monomi.fetch.devto.fetch_devto", adapter)
    assert cli.main(["fetch", "https://dev.to/alice/article"]) == 0
    assert json.loads(capsys.readouterr().out)["body"] == "Article"
    assert server.events == []
    server.connect.assert_not_awaited()


def test_search_uses_a_fresh_context_but_the_same_connection_on_captcha(
    server: FakeServer, capsys
) -> None:
    contexts = [server.context('<form id="challenge-form"></form>')]
    contexts.extend(server.context() for _ in ENGINES)
    server.connect.return_value = server.browser(*contexts)
    assert cli.main(["search", "query", "--json"]) == 0
    stdout, stderr = capsys.readouterr()
    response = json.loads(stdout)
    assert response["engines"] == ENGINES
    assert [result["engines"] for result in response["results"]] == [ENGINES]
    assert "errors" not in response
    assert stderr == ""
    server.connect.assert_awaited_once_with(ENDPOINT)
    for context in contexts:
        context.close.assert_awaited_once()
    assert server.events == [
        "acquire",
        "ensure",
        *(["close context"] * len(contexts)),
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
    initial_contexts = [first]
    page = first.new_page.return_value
    if command == "search":
        args = ["search", "query", "--json"]
        initial_contexts.extend(server.context() for _ in ENGINES[1:])
        page.content.side_effect = PlaywrightError("Browser disconnected")
        second = server.context()
    else:
        args = ["fetch", ARTICLE_URL]
        page.goto.side_effect = PlaywrightError("Browser disconnected")
        second = server.context(ARTICLE_HTML)
        second.new_page.return_value.evaluate.side_effect = lambda js: (
            [1000, True] if js.startswith("() => [") else 1000
        )
    server.connect.side_effect = [server.browser(*initial_contexts), server.browser(second)]
    assert cli.main(args) == 0
    stdout, stderr = capsys.readouterr()
    response = json.loads(stdout)
    if command == "search":
        assert response["engines"] == ENGINES
        assert "errors" not in response
        assert second.new_page.return_value.goto.await_args == page.goto.await_args
    else:
        assert response["fallbacks"] == [
            {"backend": "camoufox+trafilatura", "error": "error: Browser disconnected"}
        ]
    assert stderr == ""
    assert server.connect.await_args_list == [call(ENDPOINT), call(NEW_ENDPOINT)]
    assert server.events == [
        "acquire",
        "ensure",
        *(["close context"] * len(initial_contexts)),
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
def test_search_keeps_other_results_when_reconnecting_fails(
    failure: Exception, reason: str, server: FakeServer, capsys
) -> None:
    async def disconnect_google(url: str, **kwargs) -> None:
        if url.startswith("https://www.google.com/"):
            raise PlaywrightError("Connection closed")

    server.ensure.side_effect = [ENDPOINT, failure]
    contexts = [server.context() for _ in ENGINES]
    for context in contexts:
        context.new_page.return_value.goto.side_effect = disconnect_google
    server.connect.return_value = server.browser(*contexts)
    assert cli.main(["search", "query", "--json"]) == 0
    stdout, stderr = capsys.readouterr()
    response = json.loads(stdout)
    assert response["engines"] == ENGINES[1:]
    assert response["errors"] == [{"engine": "google", "reason": reason}]
    assert stderr == ""
    assert server.ensure.await_count == 2
    assert server.events == [
        "acquire",
        "ensure",
        *(["close context"] * len(contexts)),
        "disconnect",
        "stop driver",
        "ensure",
        "stop driver",
        "release",
    ]


def test_search_releases_the_slot_when_all_engines_fail(server: FakeServer, capsys) -> None:
    contexts = [server.context('<form id="challenge-form"></form>') for _ in ENGINES * 2]
    server.connect.return_value = server.browser(*contexts)
    assert cli.main(["search", "query", "--json"]) == 1
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    reasons = "; ".join(f"{engine}: captcha" for engine in ENGINES)
    assert stderr == f"Search failed: {reasons}\n"
    for context in contexts:
        context.close.assert_awaited_once()
    assert server.events == [
        "acquire",
        "ensure",
        *(["close context"] * len(contexts)),
        "disconnect",
        "stop driver",
        "release",
    ]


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
    server.connect.assert_not_awaited()
    assert server.events == ["acquire", "ensure", "stop driver", "release"]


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


async def test_server_wait_does_not_consume_the_connection_timeout(
    server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slow_server() -> str:
        await asyncio.sleep(0.03)
        return ENDPOINT

    async def connect(endpoint: str) -> Mock:
        await asyncio.sleep(0)
        return server.browser()

    monkeypatch.setattr(session, "_BROWSER_CONNECT_TIMEOUT_SEC", 0.01)
    server.ensure.side_effect = slow_server
    server.connect.side_effect = connect
    client = session.SharedBrowserSession()
    try:
        await client.ensure_started()
        server.connect.assert_awaited_once_with(ENDPOINT)
    finally:
        await client.close()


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
        server.events.append("close context" if stage == "close" else "finished")

    contexts = [server.context() for _ in ENGINES]
    server.connect.return_value = server.browser(*contexts)
    expected = ["acquire", "ensure"]
    if stage == "ensure":
        server.ensure.side_effect = interrupt
        expected.append("stop driver")
    elif stage == "connect":
        server.connect.side_effect = interrupt
        expected.append("stop driver")
    else:
        if stage == "goto":
            contexts[0].new_page.return_value.goto.side_effect = interrupt
        else:
            contexts[0].close.side_effect = interrupt
        expected.extend(["close context"] * len(contexts))
        expected.extend(["disconnect", "stop driver"])
    assert cli.main(["search", "query"]) == 143
    assert capsys.readouterr() == ("", "")
    if stage in ("goto", "close"):
        for context in contexts:
            context.close.assert_awaited_once()
    assert server.events == [*expected, "release"]
