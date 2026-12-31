from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Self, cast
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlsplit

import anyio
import httpx
import pytest
from jsonschema import Draft202012Validator
from mcp import types
from playwright._impl._errors import TargetClosedError
from playwright.async_api import StorageStateCookie

from monomi import crawl as crawl_module
from monomi import crawl_output as crawl_output_module
from monomi import mcp_server as mcp_server_module
from monomi import search as search_module
from monomi import serve
from monomi import signals as signals_module
from monomi.args import CrawlCommand
from monomi.browser import session as session_module
from monomi.browser.session import BrowserLaunchError, SharedBrowserSession
from monomi.browser.xvfb import is_pid_alive
from monomi.crawl import MAX_CONCURRENCY, CrawlOptions, CrawlProgress
from monomi.engines import SearchResult
from monomi.fetch import BackendHandler, BackendName
from monomi.fetch import runner as runner_module
from monomi.fetch.format import format_fetch_json
from monomi.fetch.types import (
    BackendFailedError,
    BackendOutcome,
    FetchFailedError,
    FetchFallback,
    FetchResponse,
)
from monomi.mcp_server import McpToolRuntime
from monomi.search import (
    SearchFailedError,
    SearchFailure,
    SearchResponse,
    format_search_json,
    format_search_markdown,
)
from monomi.serve import commands, slots

RESPONSE_TIMEOUT_SEC = 10.0
NO_RESPONSE_WAIT_SEC = 0.2
CHILD_TIMEOUT_SEC = 30.0
CHILD_LIVENESS_WAIT_SEC = 0.3
MARKER_POLL_INTERVAL_SEC = 0.01
CONTEXT_CLOSE_DURATION_SEC = 0.05
CLOCK_JUMP_SEC = 10_000.0
DEFAULT_TIMEOUT_MESSAGE = "timeout: the tool call did not finish within 300s"
INITIALIZE_PARAMS: dict[str, Any] = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "test-client", "version": "0.0.0"},
}

EXPECTED_SEARCH_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "lang": {"type": "string"},
    },
    "required": ["query"],
    "additionalProperties": False,
}

EXPECTED_ENGINES = ["google", "startpage", "duckduckgo", "bing", "brave"]
EXPECTED_ENGINE_NAME_SCHEMA = {"type": "string", "enum": EXPECTED_ENGINES}
EXPECTED_ENGINES_SCHEMA = {"type": "array", "items": EXPECTED_ENGINE_NAME_SCHEMA}

EXPECTED_SEARCH_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "engines": EXPECTED_ENGINES_SCHEMA,
        "tookMs": {"type": "integer"},
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "rank": {"type": "integer"},
                    "title": {"type": "string"},
                    "url": {"type": "string"},
                    "display_url": {"type": "string"},
                    "type": {"type": "string", "enum": ["organic", "video"]},
                    "snippet": {"type": "string"},
                    "engines": EXPECTED_ENGINES_SCHEMA,
                },
                "required": ["rank", "url", "engines"],
                "additionalProperties": False,
            },
        },
        "errors": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "engine": EXPECTED_ENGINE_NAME_SCHEMA,
                    "reason": {"type": "string"},
                },
                "required": ["engine", "reason"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["query", "engines", "tookMs", "results"],
    "additionalProperties": False,
}

EXPECTED_FETCH_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "url": {"type": "string"},
        "format": {"type": "string", "enum": ["markdown", "md", "html"], "default": "markdown"},
        "noAdapters": {"type": "boolean", "default": False},
        "cookies": {"type": "string"},
    },
    "required": ["url"],
    "additionalProperties": False,
}

EXPECTED_BACKENDS = [
    "StackOverflow",
    "StackExchange",
    "YouTube",
    "Twitter",
    "GitHub",
    "GitLab",
    "DEV Community",
    "HackerNews",
    "Wikipedia",
    "arXiv",
    "RSS",
    "camoufox+trafilatura",
]

EXPECTED_FETCH_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "url": {"type": "string"},
        "backend": {
            "type": "string",
            "enum": EXPECTED_BACKENDS,
        },
        "title": {"type": "string"},
        "body": {"type": "string"},
        "tookMs": {"type": "integer"},
        "fallbacks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "backend": {
                        "type": "string",
                        "enum": EXPECTED_BACKENDS,
                    },
                    "error": {"type": "string"},
                },
                "required": ["backend", "error"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["url", "backend", "body", "tookMs"],
    "additionalProperties": False,
}

SEARCH_RESPONSE = SearchResponse(
    query="weather tokyo",
    engines=["startpage", "duckduckgo", "bing", "brave"],
    took_ms=42,
    results=[
        SearchResult(
            rank=1,
            title="Tokyo Weather",
            url="https://example.test/tokyo",
            snippet="Sunny",
            engines=("startpage", "duckduckgo", "bing"),
        ),
        SearchResult(rank=2, title="", url="https://example.test/second", engines=("brave",)),
    ],
    errors=[SearchFailure(engine="google", reason="captcha")],
)
FETCH_RESPONSE = FetchResponse(
    url="https://example.test/article",
    backend="rss",
    title="Article Title",
    body="# Article Title\n\n- URL: https://example.test/article\n\nBody.",
    took_ms=7,
    fallbacks=[],
)
SEARCH_HTML_BY_HOST = {
    "www.google.com": (
        '<div class="tF2Cxc" data-hveid="1" data-ved="2">'
        '<a href="https://example.test/google"><h3>Google Result</h3></a>'
        '<div class="VwiC3b">Google snippet</div></div>'
    ),
    "www.startpage.com": (
        '<div class="w-gl"><div class="result">'
        '<a class="result-title result-link" href="https://example.test/google">Startpage Result</a>'
        "</div></div>"
    ),
    "duckduckgo.com": (
        '<article data-testid="result"><h2>'
        '<a href="https://example.test/google">Duck Result</a></h2></article>'
    ),
    "www.bing.com": (
        '<ol id="b_results"><li class="b_algo"><h2>'
        '<a href="https://example.test/google">Bing Result</a></h2></li></ol>'
    ),
    "search.brave.com": (
        '<div class="snippet" data-type="web"><a href="https://example.test/google">'
        '<div class="search-snippet-title">Brave Result</div></a></div>'
    ),
}
SEARCH_CAPTCHA_HTML = '<html><body><form id="challenge-form"></form></body></html>'
EMPTY_HTML = "<html><head></head><body></body></html>"
CLOUDFLARE_HTML = '<html><body><div id="challenge-running"></div></body></html>'
ARTICLE_URL = "https://example.test/article"
CRAWL_URL = "https://example.test/"
CRAWL_LINKS = ["https://example.test/a", "https://example.test/b"]
CRAWL_RECORDS = [{"url": url, "text": "label", "found_on": CRAWL_URL} for url in CRAWL_LINKS]
HARD_TIMEOUT_SEC = 0.5

EXPECTED_CRAWL_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "url": {"type": "string"},
        "format": {
            "type": "string",
            "enum": ["markdown", "md", "html", "links"],
            "default": "markdown",
        },
        "outputDir": {"type": "string"},
        "depth": {"type": "integer", "minimum": 1},
        "externalDepth": {"type": "integer", "minimum": 1},
        "internalHostRegex": {"type": "string"},
        "includeUrlRegex": {"type": "string"},
        "excludeUrlRegex": {"type": "string"},
        "limit": {"type": "integer", "minimum": 1},
        "respectRobots": {"type": "boolean", "default": False},
        "concurrency": {"type": "integer", "minimum": 1, "maximum": 4},
        "interval": {"type": "number", "minimum": 0},
        "timeout": {"type": "integer", "minimum": 1},
    },
    "required": ["url"],
    "additionalProperties": False,
}

EXPECTED_CRAWL_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "links": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "text": {"type": "string"},
                    "found_on": {"type": "string"},
                },
                "required": ["url", "text", "found_on"],
                "additionalProperties": False,
            },
        },
        "pages": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "body": {"type": "string"},
                    "path": {"type": "string"},
                },
                "required": ["url"],
                "oneOf": [{"required": ["body"]}, {"required": ["path"]}],
                "additionalProperties": False,
            },
        },
        "timedOut": {"type": "boolean", "const": True},
    },
    "required": ["links"],
    "additionalProperties": False,
}


class _SpySession(SharedBrowserSession):
    def __init__(self, close_warnings: list[str] | None = None) -> None:
        super().__init__()
        self.ensure_started_calls = 0
        self.close_calls = 0
        self._close_warnings = list(close_warnings or [])

    async def ensure_started(self) -> None:
        self.ensure_started_calls += 1

    async def close(self) -> list[str]:
        self.close_calls += 1
        return list(self._close_warnings)


class _FakeClock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now

    def jump_past_deadline(self) -> None:
        self.now += CLOCK_JUMP_SEC


class _LinksAdvancingClock(list[str]):
    def __init__(self, links: list[str], clock: _FakeClock, *, after: int, by: float) -> None:
        super().__init__(links)
        self._clock = clock
        self._after = after
        self._by = by

    def __iter__(self) -> Iterator[str]:
        for index, link in enumerate(super().__iter__()):
            yield link
            if index + 1 == self._after:
                self._clock.now += self._by


class _FakePage:
    def __init__(
        self,
        *,
        html: str | None = None,
        resume: asyncio.Event | None = None,
        goto_error: Exception | None = None,
        content_error: Exception | None = None,
        on_goto: Callable[[], None] | None = None,
    ) -> None:
        self.html = html
        self.resume = resume
        self.goto_error = goto_error
        self.content_error = content_error
        self.on_goto = on_goto
        self.goto_entered = asyncio.Event()
        self.url = "about:blank"

    async def goto(self, url: str, **kwargs: Any) -> None:
        self.url = url
        self.goto_entered.set()
        if self.on_goto is not None:
            self.on_goto()
        if self.resume is not None:
            await self.resume.wait()
        if self.goto_error is not None:
            raise self.goto_error

    async def content(self) -> str:
        if self.content_error is not None:
            raise self.content_error
        if self.html is None:
            return SEARCH_HTML_BY_HOST[urlsplit(self.url).netloc]
        return self.html


class _FakeRequest:
    redirected_from = None


class _FakeResponse:
    status = 200
    request = _FakeRequest()


class _FakeFetchPage:
    def on(self, event: str, handler: Any) -> None:
        pass

    def __init__(self, *, html: str, on_goto: Callable[[], None] | None = None) -> None:
        self.html = html
        self.on_goto = on_goto

    @property
    def url(self) -> str:
        return ARTICLE_URL

    async def goto(self, url: str, **kwargs: Any) -> _FakeResponse:
        if self.on_goto is not None:
            self.on_goto()
        return _FakeResponse()

    async def wait_for_load_state(self, state: str, timeout: int | None = None) -> None:
        await asyncio.sleep(60)

    async def evaluate(self, expression: str) -> Any:
        return [1000, True] if expression.startswith("() => [") else 1000

    async def content(self) -> str:
        return self.html


class _FakeContext:
    def __init__(self, page: _FakePage | _FakeFetchPage) -> None:
        self.page = page
        self.closed = asyncio.Event()
        self.close_interrupted = False

    async def new_page(self) -> Any:
        return self.page

    async def close(self) -> None:
        try:
            await asyncio.sleep(CONTEXT_CLOSE_DURATION_SEC)
        except asyncio.CancelledError:
            self.close_interrupted = True
            raise
        self.closed.set()


class _FakeBrowser:
    def __init__(self, *pages: _FakePage | _FakeFetchPage) -> None:
        self._pages = list(pages)
        self.contexts: list[_FakeContext] = []
        self.closed = asyncio.Event()

    def is_connected(self) -> bool:
        return not self.closed.is_set()

    async def close(self) -> None:
        self.closed.set()

    async def new_context(self, **kwargs: Any) -> _FakeContext:
        page = self._pages.pop(0) if self._pages else _FakePage()
        context = _FakeContext(page)
        self.contexts.append(context)
        return context


class _FakeCrawlPage:
    def on(self, event: str, handler: Any) -> None:
        pass

    def __init__(
        self,
        *,
        links: list[str] | None = None,
        late_links: list[str] | None = None,
        html: str = EMPTY_HTML,
        on_goto: Callable[[], None] | None = None,
        on_evaluate: Callable[[str], None] | None = None,
        goto_status: int = 200,
        resume: asyncio.Event | None = None,
    ) -> None:
        self.links = list(links or [])
        self.late_links = list(late_links or [])
        self.html = html
        self.on_goto = on_goto
        self.on_evaluate = on_evaluate
        self.goto_status = goto_status
        self.resume = resume
        self.goto_entered = asyncio.Event()
        self.context: _FakeCrawlContext | None = None
        self.scrolled = False
        self.url = "about:blank"

    async def goto(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.url = url
        self.goto_entered.set()
        if self.on_goto is not None:
            self.on_goto()
        if self.resume is not None:
            await self.resume.wait()
        response = _FakeResponse()
        response.status = self.goto_status
        return response

    async def wait_for_load_state(self, state: str, timeout: int | None = None) -> None:
        pass

    async def content(self) -> str:
        return self.html

    async def evaluate_handle(self, expression: str) -> AsyncMock:
        return AsyncMock(evaluate=AsyncMock(return_value=True))

    async def evaluate(self, expression: str, arg: Any = None) -> Any:
        if self.on_evaluate is not None:
            self.on_evaluate(expression)
        if "new URL(url).href" in expression:
            return arg
        if "scrollBy" in expression:
            self.scrolled = True
            return None
        if "querySelectorAll('a[href]')" in expression:
            urls = self.links + self.late_links if self.scrolled else self.links
            return self.url, self.html, ((url, "label") for url in urls)
        if expression.startswith("() => [document.documentElement?.scrollHeight"):
            return [2000, True]
        return 2000

    async def close(self) -> None:
        pass


class _FakeCrawlContext:
    def __init__(
        self, pages: list[_FakeCrawlPage], *, route_resume: asyncio.Event | None = None
    ) -> None:
        self._pages = pages
        self._next_index = 0
        self.route_resume = route_resume
        self.route_entered = asyncio.Event()
        self.closed = asyncio.Event()
        for page in pages:
            page.context = self

    async def add_init_script(self, script: str) -> None:
        pass

    async def route(self, pattern: str, handler: Any) -> None:
        self.route_entered.set()
        if self.route_resume is not None:
            await self.route_resume.wait()

    async def new_page(self) -> _FakeCrawlPage:
        page = self._pages[min(self._next_index, len(self._pages) - 1)]
        self._next_index += 1
        return page

    async def close(self) -> None:
        self.closed.set()


class _FakeCrawlBrowser:
    def __init__(self, context: _FakeCrawlContext) -> None:
        self.context = context
        self.new_context_calls = 0

    async def new_context(self) -> _FakeCrawlContext:
        self.new_context_calls += 1
        return self.context


class _FakeCrawlSession(SharedBrowserSession):
    def __init__(
        self,
        *pages: _FakeCrawlPage,
        on_ensure_started: Callable[[], None] | None = None,
        route_resume: asyncio.Event | None = None,
    ) -> None:
        super().__init__()
        self._browser = _FakeCrawlBrowser(_FakeCrawlContext(list(pages), route_resume=route_resume))
        self._on_ensure_started = on_ensure_started
        self.ensure_started_calls = 0
        self.close_calls = 0

    @property
    def browser(self) -> Any:
        return self._browser

    async def ensure_started(self) -> None:
        self.ensure_started_calls += 1
        if self._on_ensure_started is not None:
            self._on_ensure_started()

    async def close(self) -> list[str]:
        self.close_calls += 1
        return []


@pytest.fixture
def no_scroll_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("monomi.browser.render.SCROLL_STEP_WAIT_SEC", 0)


@pytest.fixture
async def connect(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[AsyncMock]:
    state_path = tmp_path / "serve.json"
    monkeypatch.setattr(commands, "get_serve_state_path", lambda port: state_path)
    monkeypatch.setattr(serve, "ensure_server_async", AsyncMock(return_value="ws://localhost/test"))
    driver = Mock(stop=AsyncMock())
    driver.firefox.connect = AsyncMock(side_effect=lambda endpoint: _FakeBrowser())
    monkeypatch.setattr(
        session_module, "async_playwright", lambda: Mock(start=AsyncMock(return_value=driver))
    )

    yield driver.firefox.connect

    with slots.idle_browser(state_path, still_running=lambda: False) as idle:
        assert idle


@pytest.fixture
async def three_cli_slots(connect: AsyncMock) -> AsyncIterator[None]:
    async with serve.browser_slot(), serve.browser_slot(), serve.browser_slot():
        yield


class _FakeBrowserSession(SharedBrowserSession):
    def __init__(
        self,
        *pages: _FakePage | _FakeFetchPage,
        on_ensure_started: Callable[[], None] | None = None,
        restart_error: Exception | None = None,
    ) -> None:
        super().__init__()
        self._browser = _FakeBrowser(*pages)
        self._on_ensure_started = on_ensure_started
        self._restart_error = restart_error
        self.ensure_started_calls = 0
        self.restart_calls = 0

    @property
    def browser(self) -> Any:
        return self._browser

    @property
    def contexts(self) -> list[_FakeContext]:
        return self._browser.contexts

    async def ensure_started(self) -> None:
        self.ensure_started_calls += 1
        if self._on_ensure_started is not None:
            self._on_ensure_started()

    async def new_context(self) -> Any:
        await self.ensure_started()
        return await self._browser.new_context()

    async def restart(self) -> None:
        self.restart_calls += 1
        if self._restart_error is not None:
            raise BrowserLaunchError(
                f"Failed to launch browser: {self._restart_error}"
            ) from self._restart_error
        self._browser = _FakeBrowser()

    async def close(self) -> list[str]:
        return []


@dataclass
class _SearchCall:
    session: SharedBrowserSession
    query: str
    lang: str | None


class _FakeSearch:
    def __init__(self, outcome: SearchResponse | Exception) -> None:
        self.outcome = outcome
        self.calls: list[_SearchCall] = []

    async def __call__(
        self,
        session: SharedBrowserSession,
        query: str,
        *,
        lang: str | None = None,
        deadline: float | None = None,
    ) -> SearchResponse:
        self.calls.append(_SearchCall(session=session, query=query, lang=lang))
        await session.ensure_started()
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


@dataclass
class _BlockedSearchCall:
    query: str
    remaining_budget_sec: float


class _BlockingSearch:
    def __init__(self) -> None:
        self.calls: list[_BlockedSearchCall] = []
        self.first_call_started = asyncio.Event()
        self.waiting = asyncio.Event()
        self.cancelled: set[str] = set()
        self.release = asyncio.Event()

    async def __call__(
        self,
        session: SharedBrowserSession,
        query: str,
        *,
        lang: str | None = None,
        deadline: float | None = None,
    ) -> SearchResponse:
        assert deadline is not None
        if query == "waiting":
            self.waiting.set()
        try:
            await session.ensure_started()
            self.calls.append(
                _BlockedSearchCall(
                    query=query, remaining_budget_sec=deadline - signals_module.now_monotonic()
                )
            )
            if query == "first":
                self.first_call_started.set()
                await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.add(query)
            raise
        return SEARCH_RESPONSE


@pytest.fixture
def blocking_search(monkeypatch: pytest.MonkeyPatch, connect: AsyncMock) -> _BlockingSearch:
    search = _BlockingSearch()
    monkeypatch.setattr(mcp_server_module, "execute_search", search)
    return search


class _FakeFetch:
    def __init__(self, outcome: FetchResponse | Exception) -> None:
        self.outcome = outcome
        self.urls: list[str] = []
        self.html_formats: list[bool] = []

    async def __call__(
        self,
        url: str,
        *,
        session: SharedBrowserSession | None = None,
        no_adapters: bool = False,
        html: bool = False,
        cookies: list[StorageStateCookie] | None = None,
        deadline: float | None = None,
    ) -> FetchResponse:
        self.urls.append(url)
        self.html_formats.append(html)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class _FakeStdin:
    def __init__(self) -> None:
        self._lines: asyncio.Queue[str | None] = asyncio.Queue()

    def __aiter__(self) -> AsyncIterator[str]:
        return self._read_lines()

    async def _read_lines(self) -> AsyncIterator[str]:
        while True:
            line = await self._lines.get()
            if line is None:
                return
            yield line

    def send(self, message: dict[str, Any]) -> None:
        self.send_raw(json.dumps(message) + "\n")

    def send_raw(self, line: str) -> None:
        self._lines.put_nowait(line)

    def close(self) -> None:
        self._lines.put_nowait(None)


class _FakeStdout:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self._partial_line = ""
        self._received = asyncio.Event()

    async def write(self, text: str) -> None:
        self._partial_line += text
        while "\n" in self._partial_line:
            line, self._partial_line = self._partial_line.split("\n", 1)
            self.messages.append(json.loads(line))
            self._received.set()

    async def flush(self) -> None:
        pass

    def find_response(self, request_id: int) -> dict[str, Any] | None:
        return next((message for message in self.messages if message.get("id") == request_id), None)

    def errors_without_id(self) -> list[dict[str, Any]]:
        return [
            message for message in self.messages if "id" not in message or message["id"] is None
        ]

    async def wait_for_response(self, request_id: int) -> dict[str, Any]:
        deadline = time.monotonic() + RESPONSE_TIMEOUT_SEC
        while True:
            self._received.clear()
            response = self.find_response(request_id)
            if response is not None:
                return response
            remaining_sec = deadline - time.monotonic()
            assert remaining_sec > 0, f"no response for request {request_id}"
            await asyncio.wait_for(self._received.wait(), timeout=remaining_sec)

    async def assert_no_response(self, request_id: int) -> None:
        await asyncio.sleep(NO_RESPONSE_WAIT_SEC)
        response = self.find_response(request_id)
        assert response is None, f"unexpected response for request {request_id}: {response}"


class _McpTestClient:
    def __init__(
        self, runtime: McpToolRuntime, *, request_meta: dict[str, Any] | None = None
    ) -> None:
        self._runtime = runtime
        self._request_meta = request_meta
        self.stdin = _FakeStdin()
        self.stdout = _FakeStdout()
        self.initialize_response: dict[str, Any] = {}
        self._serve_task: asyncio.Task[None] | None = None
        self._last_request_id = 0

    async def __aenter__(self) -> Self:
        self._serve_task = asyncio.create_task(self._serve())
        if self._request_meta is None:
            self.initialize_response = await self.request("initialize", INITIALIZE_PARAMS)
            self.notify("notifications/initialized")
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.stdin.close()
        assert self._serve_task is not None
        await asyncio.wait_for(self._serve_task, timeout=RESPONSE_TIMEOUT_SEC)

    async def _serve(self) -> None:
        await mcp_server_module._serve_over_stdio(
            self._runtime,
            stdin=cast(Any, self.stdin),
            stdout=cast(Any, self.stdout),
        )

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self.stdin.send(message)

    def send_request(self, method: str, params: dict[str, Any] | None = None) -> int:
        self._last_request_id += 1
        request_id = self._last_request_id
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if self._request_meta is not None:
            params = {**(params or {}), "_meta": self._request_meta}
        if params is not None:
            message["params"] = params
        self.stdin.send(message)
        return request_id

    async def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        request_id = self.send_request(method, params)
        return await self.stdout.wait_for_response(request_id)

    def send_tool_call(self, name: str, arguments: dict[str, Any] | None = None) -> int:
        params: dict[str, Any] = {"name": name}
        if arguments is not None:
            params["arguments"] = arguments
        return self.send_request("tools/call", params)

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        request_id = self.send_tool_call(name, arguments)
        return await self.stdout.wait_for_response(request_id)


def _single_text_block(result: dict[str, Any]) -> str:
    content = result["content"]
    assert len(content) == 1
    assert content[0]["type"] == "text"
    return str(content[0]["text"])


def _tool_error_text(response: dict[str, Any]) -> str:
    assert "error" not in response, response
    result = response["result"]
    assert result["isError"] is True
    assert "structuredContent" not in result
    return _single_text_block(result)


def _assert_success(response: dict[str, Any]) -> dict[str, Any]:
    assert "error" not in response, response
    result = response["result"]
    assert result.get("isError", False) is False
    return result


def _assert_json_success(response: dict[str, Any]) -> dict[str, Any]:
    result = _assert_success(response)
    assert json.loads(_single_text_block(result)) == result["structuredContent"]
    return result


def _jsonrpc_error(response: dict[str, Any]) -> dict[str, Any]:
    assert "result" not in response, response
    return response["error"]


async def test_initialize_reports_server_name_without_starting_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _SpySession()
    fake_search = _FakeSearch(SEARCH_RESPONSE)
    monkeypatch.setattr(mcp_server_module, "execute_search", fake_search)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        pass

    result = _assert_success(client.initialize_response)
    assert result["serverInfo"]["name"] == "monomi"
    assert "tools" in result["capabilities"]
    assert fake_search.calls == []
    assert session.ensure_started_calls == 0


SKILLS_META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": INITIALIZE_PARAMS["clientInfo"],
    "io.modelcontextprotocol/clientCapabilities": {
        "extensions": {"io.modelcontextprotocol/skills": {}}
    },
}


async def test_tool_listing_does_not_require_the_skill_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    load = Mock(side_effect=FileNotFoundError("SKILL.md"))
    monkeypatch.setattr(mcp_server_module, "load_skill", load)
    async with _McpTestClient(McpToolRuntime(), request_meta=SKILLS_META) as client:
        _assert_success(await client.request("server/discover"))
        _assert_success(await client.request("tools/list"))
        load.assert_not_called()
        _jsonrpc_error(await client.request("skills/list"))
        _assert_success(await client.request("tools/list"))


async def test_skills_extension_serves_the_browse_bundle_without_starting_browser() -> None:
    session = _SpySession()
    runtime = McpToolRuntime(session_factory=lambda: session)
    async with _McpTestClient(runtime, request_meta=SKILLS_META) as client:
        discovery = _assert_success(await client.request("server/discover"))
        assert "resources" in discovery["capabilities"]
        assert "io.modelcontextprotocol/skills" in discovery["capabilities"]["extensions"]

        (skill,) = _assert_success(await client.request("skills/list"))["skills"]
        assert skill["frontmatter"]["name"] == "monomi-browse"
        assert skill["frontmatter"]["description"]
        assert skill["uri"] == "skill://monomi-browse/SKILL.md"
        details = _assert_success(await client.request("skills/get", {"uri": skill["uri"]}))
        assert details["skill"] == skill

        uris = {resource["uri"] for resource in skill["resources"]}
        assert skill["uri"] in uris
        root = Path(__file__).resolve().parents[1] / "src/monomi/skills/mcp"
        expected = {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file()
        }
        expected["SKILL.md"] = expected.pop("SKILL.mcp.md")
        assert len(expected) == 12
        assert uris == {f"skill://monomi-browse/{name}" for name in expected}
        for name, body in expected.items():
            uri = f"skill://monomi-browse/{name}"
            result = _assert_success(await client.request("resources/read", {"uri": uri}))
            (content,) = result["contents"]
            assert content["uri"] == uri
            assert content["text"].encode() == body
            if name.endswith(".md"):
                assert 'browse {"args":[' in content["text"]
                assert "monomi browse " not in content["text"]
    assert session.ensure_started_calls == 0


@pytest.mark.parametrize("method", ["skills/get", "resources/read"])
async def test_skill_requests_reject_unknown_and_local_uris(method: str, tmp_path: Path) -> None:
    local = tmp_path / "SKILL.md"
    local.write_text("private", encoding="utf-8")
    async with _McpTestClient(McpToolRuntime(), request_meta=SKILLS_META) as client:
        for uri in ("skill://unknown/SKILL.md", local.as_uri()):
            error = _jsonrpc_error(await client.request(method, {"uri": uri}))
            assert "private" not in str(error)


async def test_tools_list_advertises_all_schemas_without_starting_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _SpySession()
    fake_fetch = _FakeFetch(FETCH_RESPONSE)
    monkeypatch.setattr(mcp_server_module, "execute_fetch", fake_fetch)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.request("tools/list")

    result = _assert_success(response)
    assert [tool["name"] for tool in result["tools"]] == ["search", "fetch", "crawl", "browse"]
    search_tool, fetch_tool, crawl_tool, browse_tool = result["tools"]
    assert search_tool["inputSchema"] == EXPECTED_SEARCH_INPUT_SCHEMA
    assert search_tool["outputSchema"] == EXPECTED_SEARCH_OUTPUT_SCHEMA
    assert fetch_tool["inputSchema"] == EXPECTED_FETCH_INPUT_SCHEMA
    assert fetch_tool["outputSchema"] == EXPECTED_FETCH_OUTPUT_SCHEMA
    assert crawl_tool["inputSchema"] == EXPECTED_CRAWL_INPUT_SCHEMA
    assert crawl_tool["outputSchema"] == EXPECTED_CRAWL_OUTPUT_SCHEMA
    description = browse_tool["description"]
    assert "same permissions as the CLI" in description
    assert "-s=name" in description
    assert "snapshot" in description and "ref" in description
    assert "Stop if the session is lost" in description
    assert browse_tool["inputSchema"] == {
        "type": "object",
        "properties": {"args": {"type": "array", "items": {"type": "string"}}},
        "required": ["args"],
        "additionalProperties": False,
    }
    assert browse_tool["outputSchema"] == {
        "type": "object",
        "properties": {
            "stdout": {"type": "string"},
            "stderr": {"type": "string"},
            "exitCode": {"type": "integer"},
        },
        "required": ["stdout", "stderr", "exitCode"],
        "additionalProperties": False,
    }
    assert fake_fetch.urls == []
    assert session.ensure_started_calls == 0


async def test_search_returns_cli_json_as_structured_content_and_cli_markdown_as_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _SpySession()
    fake_search = _FakeSearch(SEARCH_RESPONSE)
    monkeypatch.setattr(mcp_server_module, "execute_search", fake_search)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool(
            "search",
            {"query": "weather tokyo", "lang": "JA"},
        )

    result = _assert_success(response)
    assert result["structuredContent"] == format_search_json(SEARCH_RESPONSE)
    assert result["structuredContent"]["results"][1] == {
        "rank": 2,
        "url": "https://example.test/second",
        "display_url": "example.test › second",
        "type": "organic",
        "engines": ["brave"],
    }
    assert _single_text_block(result) == format_search_markdown(SEARCH_RESPONSE)
    assert fake_search.calls == [_SearchCall(session=session, query="weather tokyo", lang="JA")]
    assert session.ensure_started_calls == 1
    assert session.close_calls == 1


async def test_fetch_returns_the_same_json_in_both_content_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _SpySession()
    fake_fetch = _FakeFetch(FETCH_RESPONSE)
    monkeypatch.setattr(mcp_server_module, "execute_fetch", fake_fetch)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("fetch", {"url": "  https://example.test/article  "})

    result = _assert_json_success(response)
    assert result["structuredContent"] == format_fetch_json(FETCH_RESPONSE)
    assert result["structuredContent"]["backend"] == "RSS"
    assert "fallbacks" not in result["structuredContent"]
    assert fake_fetch.urls == ["https://example.test/article"]


async def test_browse_returns_builtin_help_without_a_free_browser_slot_or_cwd_imports(
    three_cli_slots: None, connect: AsyncMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    expected = await anyio.run_process([sys.executable, "-m", "playwright", "cli", "--help"])
    monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
    monkeypatch.chdir(tmp_path)
    for name in ("monomi.py", "playwright.py"):
        (tmp_path / name).write_text('raise AssertionError("unexpected import from cwd")')

    async with serve.browser_slot(), _McpTestClient(McpToolRuntime()) as client:
        response = await client.call_tool("browse", {"args": ["--help"]})

    assert "PYTHONSAFEPATH" not in os.environ
    result = _assert_success(response)
    help_text = expected.stdout.decode()
    assert result["structuredContent"] == {"stdout": help_text, "stderr": "", "exitCode": 0}
    assert _single_text_block(result) == help_text
    connect.assert_not_awaited()


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["-s=work", "open", "https://example.test/?q=a&b=c", "--config=local file.json"],
        ["--session", "work", "run-code", "async page => '$(echo x); $HOME'"],
        ["upload", "a b.txt", ""],
        ["state-load", "state.json"],
        ["state-save"],
        ["install"],
        ["install-browser"],
        ["kill-all"],
        ["--future-option", "unknown-command", "--", "x\ny"],
    ],
)
async def test_browse_passes_argv_verbatim_without_a_shell_or_mcp_stdin(
    monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    spawn = AsyncMock(
        return_value=Mock(returncode=0, communicate=AsyncMock(return_value=(b"", b"")))
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    session_factory = Mock(side_effect=AssertionError("unexpected browser session"))
    async with _McpTestClient(McpToolRuntime(session_factory=session_factory)) as client:
        response = await client.call_tool("browse", {"args": args})

    assert _single_text_block(_assert_success(response)) == ""
    (call,) = spawn.await_args_list
    assert call.args == (sys.executable, "-m", "monomi", "browse", *args)
    assert call.kwargs["stdin"] == subprocess.DEVNULL
    assert not call.kwargs.get("shell")
    assert call.kwargs.get("cwd") is None


async def test_browse_preserves_cli_error_output_and_stderr_on_zero_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stdout = "### Error\nNo such element: \u2603\n"
    stderr = "warning\r\n"
    process = Mock(
        returncode=0, communicate=AsyncMock(return_value=(stdout.encode(), stderr.encode()))
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    async with _McpTestClient(McpToolRuntime()) as client:
        response = await client.call_tool("browse", {"args": ["click", "e1"]})

    result = _assert_success(response)
    assert result["structuredContent"] == {"stdout": stdout, "stderr": stderr, "exitCode": 0}
    assert result["content"] == [{"type": "text", "text": stdout}, {"type": "text", "text": stderr}]


def _fetch_session() -> AsyncMock:
    session = AsyncMock()
    session.close.return_value = []
    page = session.new_context.return_value.new_page.return_value
    page.on = Mock()
    page.url = ARTICLE_URL
    page.evaluate.side_effect = lambda js: [1000, True] if js.startswith("() => [") else 1000
    page.goto.return_value = Mock(status=200)
    page.content.return_value = (Path(__file__).parent / "fixtures/flow/article.html").read_text()
    return session


@pytest.mark.parametrize("directory_setting", [None, "", "custom"])
async def test_fetch_uses_only_the_named_cookie_file_for_this_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, directory_setting: str | None
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    directory = tmp_path / "monomi" / "cookies"
    if directory_setting is None:
        monkeypatch.delenv("MONOMI_COOKIES_DIR", raising=False)
    elif directory_setting == "":
        monkeypatch.setenv("MONOMI_COOKIES_DIR", "")
    else:
        directory = tmp_path / directory_setting
        monkeypatch.setenv("MONOMI_COOKIES_DIR", str(directory))
    directory.mkdir(parents=True)
    cookie = {"domain": "example.test", "path": "/", "name": "session", "value": "private-token"}
    state = {"cookies": [cookie, {**cookie, "domain": "other.test"}]}
    (directory / "state").write_text(json.dumps(state), encoding="utf-8")
    first, second = _fetch_session(), _fetch_session()
    rss = AsyncMock(return_value=BackendOutcome(body="Feed"))
    _install_execute_fetch_overrides(monkeypatch, {"rss": rss})
    runtime = McpToolRuntime(session_factory=Mock(side_effect=[first, second, _SpySession()]))
    async with _McpTestClient(runtime) as client:
        response = await client.call_tool(
            "fetch", {"url": f"  {ARTICLE_URL}  ", "cookies": "state", "noAdapters": False}
        )
        direct = await client.call_tool("fetch", {"url": ARTICLE_URL, "noAdapters": True})
        rss.assert_not_awaited()
        normal = await client.call_tool("fetch", {"url": ARTICLE_URL, "noAdapters": False})

    for result in (response, direct):
        assert _assert_success(result)["structuredContent"]["backend"] == "camoufox+trafilatura"
    context = first.new_context.return_value
    context.add_cookies.assert_awaited_once_with([{**cookie, "expires": -1}])
    assert context.mock_calls[0][0] == "add_cookies"
    assert context.new_page.return_value.goto.await_args.args == (ARTICLE_URL,)
    context.close.assert_awaited_once()
    second.new_context.return_value.add_cookies.assert_not_awaited()
    assert _assert_success(normal)["structuredContent"]["backend"] == "RSS"


async def test_invalid_cookie_files_never_start_a_browser_or_end_the_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = tmp_path / "configured"
    default = tmp_path / "monomi" / "cookies"
    default.mkdir(parents=True)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("MONOMI_COOKIES_DIR", str(directory))
    valid = '{"cookies": []}'
    (default / "state").write_text(valid)
    outside = tmp_path / "outside"
    outside.write_text(valid)
    session = _fetch_session()
    runtime = McpToolRuntime(session_factory=lambda: session)
    async with _McpTestClient(runtime) as client:

        async def reject(filename: str) -> None:
            response = await client.call_tool("fetch", {"url": ARTICLE_URL, "cookies": filename})
            assert "cookies" in _tool_error_text(response), filename
            assert "private-token" not in str(response)
            session.ensure_started.assert_not_awaited()
            session.new_context.assert_not_awaited()

        await reject("state")
        directory.mkdir()
        await reject("state")
        (directory / "sub").mkdir()
        (directory / "sub" / "state").write_text(valid)
        for name in (
            "",
            ".",
            "..",
            "sub",
            "sub/state",
            r"sub\state",
            "../outside",
            str(outside),
            r"C:\state",
            "C:state",
            "state\0",
        ):
            await reject(name)
        for content in (b"\xffprivate-token", b"{private-token", b"bad\tprivate-token"):
            (directory / "state").write_bytes(content)
            await reject("state")
        (directory / "state").write_text(valid)
        response = await client.call_tool("fetch", {"url": ARTICLE_URL, "cookies": "state"})
        assert _assert_success(response)["structuredContent"]["backend"] == "camoufox+trafilatura"
    captured = capsys.readouterr()
    assert "private-token" not in captured.err + captured.out


@pytest.mark.skipif(sys.platform == "win32", reason="Requires POSIX file operations")
async def test_cookie_files_cannot_escape_through_links_or_block_on_a_pipe(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    directory = tmp_path / "configured"
    directory.mkdir()
    monkeypatch.setenv("MONOMI_COOKIES_DIR", str(directory))
    outside = tmp_path / "outside"
    outside.write_text('{"cookies": []}')
    (directory / "link").symlink_to(outside)
    (directory / "hardlink").hardlink_to(outside)
    os.mkfifo(directory / "fifo")
    session = _SpySession()
    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        for filename in ("link", "hardlink", "fifo"):
            response = await client.call_tool("fetch", {"url": ARTICLE_URL, "cookies": filename})
            assert "cookies" in _tool_error_text(response)
    assert session.ensure_started_calls == 0


@pytest.mark.skipif(sys.platform == "win32", reason="Requires renaming an open file")
async def test_fetch_reads_the_verified_cookie_file_even_if_the_name_is_replaced(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    directory = tmp_path / "configured"
    directory.mkdir()
    monkeypatch.setenv("MONOMI_COOKIES_DIR", str(directory))
    path = directory / "state"
    path.write_text("example.test\tFALSE\t/\tTRUE\t0\tsid\toriginal\n")
    outside = tmp_path / "outside"
    outside.write_text("example.test\tFALSE\t/\tTRUE\t0\tsid\treplacement\n")
    original = path.stat()
    fstat = os.fstat

    def replace_after_stat(fd: int) -> os.stat_result:
        opened = fstat(fd)
        if os.path.samestat(opened, original) and not path.is_symlink():
            path.rename(directory / "previous")
            path.symlink_to(outside)
        return opened

    monkeypatch.setattr(os, "fstat", replace_after_stat)
    session = _fetch_session()
    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("fetch", {"url": ARTICLE_URL, "cookies": "state"})
    _assert_success(response)
    assert path.is_symlink()
    applied = session.new_context.return_value.add_cookies.await_args.args[0]
    assert [cookie["value"] for cookie in applied] == ["original"]


async def test_concurrent_cookie_fetches_keep_playwright_debug_off_until_shutdown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    debug = {"DEBUGP": "1", "DEBUG": "pw:*", "DEBUG_FILE": str(tmp_path / "protocol.log")}
    for key, value in debug.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("MONOMI_COOKIES_DIR", str(tmp_path))
    (tmp_path / "session").write_text("example.test\tFALSE\t/\tTRUE\t0\tsid\tprivate-token\n")
    first, second = _fetch_session(), _fetch_session()
    started, release = asyncio.Event(), asyncio.Event()

    async def wait_to_apply(cookies: list[StorageStateCookie]) -> None:
        assert cookies[0]["value"] == "private-token"
        assert debug.keys().isdisjoint(os.environ)
        started.set()
        await release.wait()
        assert debug.keys().isdisjoint(os.environ)
        raise RuntimeError("bad cookie: private-token")

    first.new_context.return_value.add_cookies.side_effect = wait_to_apply
    first.new_context.return_value.close.side_effect = RuntimeError("context failed: private-token")
    first.close.return_value = ["session failed: private-token"]
    runtime = McpToolRuntime(session_factory=Mock(side_effect=[first, second]))
    arguments = {"url": ARTICLE_URL, "cookies": "session"}
    async with _McpTestClient(runtime) as client:
        pending = client.send_tool_call("fetch", arguments)
        await asyncio.wait_for(started.wait(), RESPONSE_TIMEOUT_SEC)
        _assert_success(await client.call_tool("fetch", arguments))
        assert debug.keys().isdisjoint(os.environ)
        release.set()
        error = _tool_error_text(await client.stdout.wait_for_response(pending))
    assert error == "Fetch failed: camoufox: error: could not apply cookies"
    captured = capsys.readouterr()
    assert "private-token" not in captured.out + captured.err
    assert "context failed" in captured.err
    assert "session failed" in captured.err
    assert {key: os.environ[key] for key in debug} == debug


async def test_fetch_omits_title_when_the_page_has_none(monkeypatch: pytest.MonkeyPatch) -> None:
    untitled = FetchResponse(
        url="https://example.test/article",
        backend="camoufox",
        title=None,
        body="- URL: https://example.test/article\n\nBody.",
        took_ms=9,
        fallbacks=[FetchFallback(backend="rss", error="http 403")],
    )
    fake_fetch = _FakeFetch(untitled)
    monkeypatch.setattr(mcp_server_module, "execute_fetch", fake_fetch)

    async with _McpTestClient(McpToolRuntime(session_factory=_SpySession)) as client:
        response = await client.call_tool("fetch", {"url": "https://example.test/article"})

    result = _assert_json_success(response)
    assert result["structuredContent"] == format_fetch_json(untitled)
    assert "title" not in result["structuredContent"]


@pytest.mark.parametrize(
    ("content", "valid"),
    [
        ({}, False),
        ({"links": [], "urls": []}, False),
        ({"links": [], "timedOut": False}, False),
        ({"links": [], "timedOut": True}, True),
        ({"links": []}, True),
        ({"links": [], "pages": []}, True),
        ({"links": [], "pages": [{"url": CRAWL_URL, "body": "body"}]}, True),
        ({"links": [], "pages": [{"url": CRAWL_URL, "path": "/tmp/page"}]}, True),
        ({"links": [], "pages": [{"url": CRAWL_URL}]}, False),
        ({"links": [], "pages": [{"url": CRAWL_URL, "body": "x", "path": "p"}]}, False),
        ({"links": [], "pages": [{"url": CRAWL_URL, "body": 7}]}, False),
    ],
)
def test_crawl_output_schema_validates_page_shapes(content: dict[str, Any], valid: bool) -> None:
    validator = Draft202012Validator(mcp_server_module.CRAWL_OUTPUT_SCHEMA)
    assert validator.is_valid(content) is valid


@pytest.mark.parametrize(
    ("arguments", "html"),
    [
        ({}, False),
        ({"format": "markdown"}, False),
        ({"format": "md"}, False),
        ({"format": "html"}, True),
    ],
)
async def test_fetch_passes_the_selected_format_to_the_shared_runner(
    monkeypatch: pytest.MonkeyPatch, arguments: dict[str, str], html: bool
) -> None:
    fake_fetch = _FakeFetch(FETCH_RESPONSE)
    monkeypatch.setattr(mcp_server_module, "execute_fetch", fake_fetch)
    async with _McpTestClient(McpToolRuntime(session_factory=_SpySession)) as client:
        response = await client.call_tool("fetch", {"url": ARTICLE_URL, **arguments})
    assert _assert_json_success(response)["structuredContent"]["body"] == FETCH_RESPONSE.body
    assert fake_fetch.html_formats == [html]


async def test_fetch_html_returns_rendered_html_without_using_adapters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _fetch_session()
    page = session.new_context.return_value.new_page.return_value
    html = "<html><body>Rendered</body></html>"
    page.content.return_value = html
    rss = AsyncMock(return_value=BackendOutcome(body="Feed"))
    _install_execute_fetch_overrides(monkeypatch, {"rss": rss})
    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("fetch", {"url": ARTICLE_URL, "format": "html"})
    result = _assert_json_success(response)
    assert result["structuredContent"]["body"] == html
    assert "title" not in result["structuredContent"]
    rss.assert_not_awaited()


@pytest.mark.parametrize(
    ("arguments", "format"),
    [
        ({}, "markdown"),
        ({"format": "markdown"}, "markdown"),
        ({"format": "md"}, "markdown"),
        ({"format": "html"}, "html"),
        ({"format": "links"}, "links"),
    ],
)
async def test_crawl_returns_selected_page_format_and_discovered_links(
    no_scroll_wait: None, arguments: dict[str, str], format: str
) -> None:
    html = "<html><body>Rendered content</body></html>"
    session = _FakeCrawlSession(_FakeCrawlPage(links=CRAWL_LINKS, html=html))
    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("crawl", {"url": CRAWL_URL, "limit": 1, **arguments})
    result = _assert_json_success(response)
    content = result["structuredContent"]
    assert "urls" not in content
    assert content["links"] == CRAWL_RECORDS
    if format == "links":
        assert "pages" not in content
    else:
        (page,) = content["pages"]
        assert page["url"] == CRAWL_URL
        if format == "html":
            assert page["body"] == html
        else:
            assert f"- URL: {CRAWL_URL}" in page["body"]


@pytest.mark.parametrize(("format", "suffix"), [("markdown", "md"), ("md", "md"), ("html", "html")])
async def test_crawl_saves_pages_under_state_directory_without_overwriting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_scroll_wait: None, format: str, suffix: str
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    directory = tmp_path / "monomi" / "crawl" / "saved"
    directory.mkdir(parents=True)
    existing = directory / f"0001.{suffix}"
    existing.write_text("keep", encoding="utf-8")
    html = "<html><body>Saved</body></html>"
    session = _FakeCrawlSession(_FakeCrawlPage(html=html))
    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool(
            "crawl", {"url": CRAWL_URL, "format": format, "outputDir": "saved"}
        )
    result = _assert_json_success(response)
    path = directory / f"0002.{suffix}"
    assert result["structuredContent"] == {
        "links": [],
        "pages": [{"url": CRAWL_URL, "path": str(path)}],
    }
    assert existing.read_text(encoding="utf-8") == "keep"
    saved = path.read_text(encoding="utf-8")
    if format == "html":
        assert saved == html
    else:
        assert f"- URL: {CRAWL_URL}" in saved


async def test_crawl_save_failure_returns_error_and_keeps_previous_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_scroll_wait: None
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    original_save = crawl_output_module.PageDirectory.save

    def fail_second_save(
        directory: crawl_output_module.PageDirectory, progress: CrawlProgress, url: str, body: str
    ) -> None:
        if directory.next_index == 2:
            raise crawl_module.CrawlError(f"Cannot save {directory.path / '0002.html'}: disk full")
        original_save(directory, progress, url, body)

    monkeypatch.setattr(crawl_output_module.PageDirectory, "save", fail_second_save)
    html = "<html><body>First</body></html>"
    session = _FakeCrawlSession(_FakeCrawlPage(links=CRAWL_LINKS[:1], html=html), _FakeCrawlPage())
    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool(
            "crawl", {"url": CRAWL_URL, "format": "html", "outputDir": "saved"}
        )
    directory = tmp_path / "monomi" / "crawl" / "saved"
    assert _tool_error_text(response) == f"Cannot save {directory / '0002.html'}: disk full"
    assert (directory / "0001.html").read_text(encoding="utf-8") == html
    assert not (directory / "0002.html").exists()
    assert session.browser.context.closed.is_set()


@pytest.mark.skipif(sys.platform == "win32", reason="Requires POSIX symbolic links")
@pytest.mark.parametrize("link_target", ["root", "child"])
async def test_crawl_rejects_symlinked_output_directories(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, link_target: str
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    root = tmp_path / "monomi" / "crawl"
    root.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    if link_target == "root":
        root.symlink_to(outside, target_is_directory=True)
    else:
        root.mkdir()
        (root / "saved").symlink_to(outside, target_is_directory=True)
    session = _SpySession()
    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("crawl", {"url": CRAWL_URL, "outputDir": "saved"})
    assert "Cannot save" in _tool_error_text(response)
    assert not list(outside.iterdir())
    assert session.ensure_started_calls == 0


@pytest.mark.skipif(sys.platform == "win32", reason="Requires POSIX symbolic links")
@pytest.mark.parametrize("move_root", [False, True])
def test_crawl_cannot_save_to_a_moved_directory(tmp_path: Path, move_root: bool) -> None:
    root = tmp_path / "crawl"
    outside = tmp_path / "outside"
    directory = crawl_output_module.prepare_page_directory("saved", root)
    target = root if move_root else directory.path
    target.rename(outside)
    target.symlink_to(outside, target_is_directory=True)
    with pytest.raises(crawl_module.CrawlError, match="Cannot save"):
        directory.save(CrawlProgress(format="html"), CRAWL_URL, "page")
    assert not list(outside.rglob("*.html"))


async def test_crawl_timeout_closes_context_without_waiting_for_blocked_save(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_scroll_wait: None
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(mcp_server_module, "MCP_CRAWL_TIMEOUT_SEC", HARD_TIMEOUT_SEC)
    started = threading.Event()
    release = threading.Event()

    def blocked_save(
        directory: crawl_output_module.PageDirectory, progress: CrawlProgress, url: str, body: str
    ) -> None:
        started.set()
        if not release.wait(5):
            raise AssertionError("Crawl did not return while the save was blocked")

    monkeypatch.setattr(crawl_output_module.PageDirectory, "save", blocked_save)
    session = _FakeCrawlSession(_FakeCrawlPage())
    try:
        async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
            async with asyncio.timeout(3):
                response = await client.call_tool(
                    "crawl", {"url": CRAWL_URL, "format": "html", "outputDir": "saved"}
                )
        assert started.is_set()
        assert session.browser.context.closed.is_set()
        assert _assert_json_success(response)["structuredContent"] == {
            "links": [],
            "pages": [],
            "timedOut": True,
        }
    finally:
        release.set()


async def test_crawl_keeps_page_saved_before_timeout_while_resuming(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_scroll_wait: None
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    clock = _install_fake_clock(monkeypatch)
    original_save = crawl_output_module.PageDirectory.save

    def complete_then_timeout(
        directory: crawl_output_module.PageDirectory, progress: CrawlProgress, url: str, body: str
    ) -> None:
        original_save(directory, progress, url, body)
        clock.jump_past_deadline()

    monkeypatch.setattr(crawl_output_module.PageDirectory, "save", complete_then_timeout)
    session = _FakeCrawlSession(_FakeCrawlPage())
    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool(
            "crawl", {"url": CRAWL_URL, "format": "html", "outputDir": "saved", "timeout": 1}
        )
    result = _assert_json_success(response)
    path = tmp_path / "monomi" / "crawl" / "saved" / "0001.html"
    assert result["structuredContent"] == {
        "links": [],
        "pages": [{"url": CRAWL_URL, "path": str(path)}],
        "timedOut": True,
    }
    assert path.is_file()


async def test_crawl_timeout_during_save_excludes_unfinished_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_scroll_wait: None
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    clock = _install_fake_clock(monkeypatch)
    original_open = crawl_output_module.PageDirectory._open

    def slow_open(directory: crawl_output_module.PageDirectory, path: str, flags: int) -> int:
        fd = original_open(directory, path, flags)
        clock.jump_past_deadline()
        return fd

    monkeypatch.setattr(crawl_output_module.PageDirectory, "_open", slow_open)
    session = _FakeCrawlSession(_FakeCrawlPage())
    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool(
            "crawl", {"url": CRAWL_URL, "format": "html", "outputDir": "saved", "timeout": 1}
        )
    result = _assert_json_success(response)
    assert result["structuredContent"] == {
        "links": [],
        "pages": [],
        "timedOut": True,
    }
    assert session.browser.context.closed.is_set()


@pytest.mark.parametrize("format", ["markdown", "md", "html"])
async def test_crawl_timeout_before_start_returns_empty_pages(
    monkeypatch: pytest.MonkeyPatch, no_scroll_wait: None, format: str
) -> None:
    clock = _install_fake_clock(monkeypatch)
    session = _FakeCrawlSession(_FakeCrawlPage(), on_ensure_started=clock.jump_past_deadline)
    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool(
            "crawl", {"url": CRAWL_URL, "format": format, "timeout": 1}
        )
    result = _assert_json_success(response)
    assert result["structuredContent"] == {"links": [], "pages": [], "timedOut": True}
    assert session.browser.new_context_calls == 0


@pytest.mark.parametrize("format", ["markdown", "html"])
@pytest.mark.parametrize("save", [False, True])
async def test_crawl_timeout_returns_completed_pages_in_selected_format(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_scroll_wait: None, format: str, save: bool
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(mcp_server_module, "MCP_CRAWL_TIMEOUT_SEC", HARD_TIMEOUT_SEC)
    html = "<html><body>First</body></html>"
    second = _FakeCrawlPage(resume=asyncio.Event())
    session = _FakeCrawlSession(_FakeCrawlPage(links=CRAWL_LINKS, html=html), second)
    arguments: dict[str, Any] = {"url": CRAWL_URL, "format": format}
    if save:
        arguments["outputDir"] = "saved"
    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("crawl", arguments)
    result = _assert_json_success(response)
    content = result["structuredContent"]
    assert "urls" not in content
    assert content["links"] == CRAWL_RECORDS
    assert content["timedOut"] is True
    (page,) = content["pages"]
    assert page["url"] == CRAWL_URL
    if save:
        path = Path(page["path"])
        assert path.parent == tmp_path / "monomi" / "crawl" / "saved"
        assert path.is_file()
    elif format == "html":
        assert page["body"] == html
    else:
        assert f"- URL: {CRAWL_URL}" in page["body"]
    assert second.goto_entered.is_set()
    assert session.browser.context.closed.is_set()


def _capture_crawl_options(monkeypatch: pytest.MonkeyPatch) -> list[CrawlOptions]:
    captured: list[CrawlOptions] = []

    async def fake_execute_crawl(
        _session: SharedBrowserSession,
        options: CrawlOptions,
        *,
        deadline: float | None = None,
        progress: CrawlProgress | None = None,
        output_root: Path | None = None,
    ) -> CrawlProgress:
        captured.append(options)
        assert progress is not None
        return progress

    monkeypatch.setattr(mcp_server_module, "execute_crawl", fake_execute_crawl)
    return captured


async def test_crawl_returns_only_dom_links_in_both_content_fields(
    no_scroll_wait: None,
) -> None:
    session = _FakeCrawlSession(_FakeCrawlPage(links=CRAWL_LINKS))

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool(
            "crawl", {"format": "links", "url": f"  {CRAWL_URL}  ", "limit": 1}
        )

    result = _assert_json_success(response)
    assert result["structuredContent"] == {"links": CRAWL_RECORDS}
    assert session.ensure_started_calls == 1
    assert session.browser.context.closed.is_set()
    assert session.close_calls == 1


@pytest.mark.parametrize(
    ("arguments", "expected_options"),
    [
        pytest.param(
            {},
            CrawlOptions(url=CRAWL_URL, depth=2, external_depth=None, host_pattern=None, limit=100),
            id="cli-defaults",
        ),
        pytest.param(
            {
                "depth": 1,
                "externalDepth": 1,
                "limit": 5,
                "internalHostRegex": "local",
                "includeUrlRegex": "/docs/",
                "excludeUrlRegex": "\\?print=",
                "respectRobots": True,
                "concurrency": 4,
                "interval": 0.5,
            },
            CrawlOptions(
                url=CRAWL_URL,
                depth=1,
                external_depth=1,
                host_pattern=re.compile("local"),
                limit=5,
                respect_robots=True,
                concurrency=4,
                interval_sec=0.5,
                include_url_pattern=re.compile("/docs/"),
                exclude_url_pattern=re.compile("\\?print="),
            ),
            id="all-arguments",
        ),
    ],
)
async def test_crawl_maps_arguments_to_the_cli_options(
    monkeypatch: pytest.MonkeyPatch, arguments: dict[str, Any], expected_options: CrawlOptions
) -> None:
    captured = _capture_crawl_options(monkeypatch)

    async with _McpTestClient(McpToolRuntime(session_factory=_SpySession)) as client:
        response = await client.call_tool("crawl", {"url": CRAWL_URL, **arguments})

    assert _assert_json_success(response)["structuredContent"] == {
        "links": [],
        "pages": [],
    }
    assert captured == [expected_options]


async def test_crawl_visits_up_to_concurrency_pages_at_once_without_reordering_them(
    no_scroll_wait: None,
) -> None:
    second_started = asyncio.Event()
    first = _FakeCrawlPage(html="first", resume=second_started)
    second = _FakeCrawlPage(html="second", on_goto=second_started.set)
    session = _FakeCrawlSession(_FakeCrawlPage(links=CRAWL_LINKS, html="start"), first, second)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool(
            "crawl", {"url": CRAWL_URL, "format": "html", "concurrency": 2, "timeout": 10}
        )

    content = _assert_json_success(response)["structuredContent"]
    assert content == {
        "links": CRAWL_RECORDS,
        "pages": [
            {"url": CRAWL_URL, "body": "start"},
            {"url": CRAWL_LINKS[0], "body": "first"},
            {"url": CRAWL_LINKS[1], "body": "second"},
        ],
    }
    assert first.goto_entered.is_set() and second.goto_entered.is_set()
    assert session.browser.context.closed.is_set()


async def test_crawl_timeout_keeps_pages_retrieved_by_parallel_visits(
    monkeypatch: pytest.MonkeyPatch, no_scroll_wait: None
) -> None:
    monkeypatch.setattr(mcp_server_module, "MCP_CRAWL_TIMEOUT_SEC", HARD_TIMEOUT_SEC)
    first = _FakeCrawlPage(html="first", resume=asyncio.Event())
    second = _FakeCrawlPage(html="second")
    session = _FakeCrawlSession(_FakeCrawlPage(links=CRAWL_LINKS, html="start"), first, second)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool(
            "crawl", {"url": CRAWL_URL, "format": "html", "concurrency": 2}
        )

    content = _assert_json_success(response)["structuredContent"]
    assert content == {
        "links": CRAWL_RECORDS,
        "pages": [
            {"url": CRAWL_URL, "body": "start"},
            {"url": CRAWL_LINKS[1], "body": "second"},
        ],
        "timedOut": True,
    }
    assert session.browser.context.closed.is_set()


async def test_crawl_interval_does_not_wait_for_a_visit_whose_request_never_started(
    no_scroll_wait: None,
) -> None:
    def fail_before_request() -> None:
        raise RuntimeError("navigation failed before the request")

    first = _FakeCrawlPage(on_goto=fail_before_request)
    second = _FakeCrawlPage(html="second")
    retry = _FakeCrawlPage(on_goto=fail_before_request)
    session = _FakeCrawlSession(
        _FakeCrawlPage(links=CRAWL_LINKS, html="start"), first, second, retry
    )

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool(
            "crawl",
            {"url": CRAWL_URL, "format": "html", "concurrency": 2, "interval": 60, "timeout": 5},
        )

    content = _assert_json_success(response)["structuredContent"]
    assert content == {
        "links": CRAWL_RECORDS,
        "pages": [
            {"url": CRAWL_URL, "body": "start"},
            {"url": CRAWL_LINKS[1], "body": "second"},
        ],
    }
    assert second.goto_entered.is_set()
    assert first.url == retry.url == CRAWL_LINKS[0]
    assert session.browser.new_context_calls == 1


async def test_crawl_accepts_integers_beyond_float_range_as_unbounded_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _capture_crawl_options(monkeypatch)
    huge = 10**400

    async with _McpTestClient(McpToolRuntime(session_factory=_SpySession)) as client:
        response = await client.call_tool(
            "crawl",
            {
                "url": CRAWL_URL,
                "depth": huge,
                "externalDepth": huge,
                "limit": huge,
                "timeout": huge,
            },
        )

    assert _assert_json_success(response)["structuredContent"] == {
        "links": [],
        "pages": [],
    }
    (options,) = captured
    assert (options.depth, options.external_depth, options.limit) == (huge, huge, huge)


@pytest.mark.parametrize(
    ("arguments", "mentioned_argument"),
    [
        pytest.param({}, "url", id="url-missing"),
        pytest.param({"url": 7}, "url", id="url-not-string"),
        pytest.param({"url": "ftp://example.test/"}, "url", id="scheme-not-http"),
        pytest.param({"url": "/relative"}, "url", id="relative-url"),
        *[
            pytest.param({"url": CRAWL_URL, "format": value}, "format", id=f"format-{index}")
            for index, value in enumerate((None, [], {}, True, "", "HTML", "json"))
        ],
        *[
            pytest.param({"url": CRAWL_URL, "outputDir": value}, "outputDir", id=f"output-{index}")
            for index, value in enumerate(
                (None, 1, [], "", ".", "..", "/tmp/escape", "a/b", r"a\b", "C:foo", "a\0b")
            )
        ],
        pytest.param(
            {"url": CRAWL_URL, "format": "links", "outputDir": "saved"},
            "outputDir",
            id="links-with-output",
        ),
        pytest.param({"url": CRAWL_URL, "depth": -1}, "depth", id="depth-negative"),
        pytest.param({"url": CRAWL_URL, "depth": 0}, "depth", id="depth-zero"),
        pytest.param({"url": CRAWL_URL, "depth": 1.5}, "depth", id="depth-float"),
        pytest.param({"url": CRAWL_URL, "depth": "1"}, "depth", id="depth-string"),
        pytest.param({"url": CRAWL_URL, "depth": True}, "depth", id="depth-bool"),
        pytest.param({"url": CRAWL_URL, "depth": None}, "depth", id="depth-null"),
        pytest.param(
            {"url": CRAWL_URL, "externalDepth": -1}, "externalDepth", id="external-depth-negative"
        ),
        pytest.param(
            {"url": CRAWL_URL, "externalDepth": 0}, "externalDepth", id="external-depth-zero"
        ),
        pytest.param(
            {"url": CRAWL_URL, "externalDepth": True}, "externalDepth", id="external-depth-bool"
        ),
        pytest.param({"url": CRAWL_URL, "limit": 0}, "limit", id="limit-zero"),
        pytest.param({"url": CRAWL_URL, "limit": False}, "limit", id="limit-bool"),
        pytest.param({"url": CRAWL_URL, "concurrency": 0}, "concurrency", id="concurrency-zero"),
        pytest.param(
            {"url": CRAWL_URL, "concurrency": MAX_CONCURRENCY + 1},
            "concurrency",
            id="concurrency-above-maximum",
        ),
        pytest.param({"url": CRAWL_URL, "concurrency": 1.5}, "concurrency", id="concurrency-float"),
        pytest.param({"url": CRAWL_URL, "concurrency": True}, "concurrency", id="concurrency-bool"),
        pytest.param({"url": CRAWL_URL, "concurrency": None}, "concurrency", id="concurrency-null"),
        pytest.param({"url": CRAWL_URL, "interval": -1}, "interval", id="interval-negative"),
        pytest.param({"url": CRAWL_URL, "interval": -0.0}, "interval", id="interval-negative-zero"),
        pytest.param({"url": CRAWL_URL, "interval": "1"}, "interval", id="interval-string"),
        pytest.param({"url": CRAWL_URL, "interval": True}, "interval", id="interval-bool"),
        pytest.param({"url": CRAWL_URL, "interval": None}, "interval", id="interval-null"),
        pytest.param({"url": CRAWL_URL, "interval": 10**400}, "interval", id="interval-huge"),
        pytest.param({"url": CRAWL_URL, "respectRobots": 1}, "respectRobots", id="robots-integer"),
        pytest.param({"url": CRAWL_URL, "respectRobots": None}, "respectRobots", id="robots-null"),
        pytest.param({"url": CRAWL_URL, "timeout": 0}, "timeout", id="timeout-zero"),
        pytest.param({"url": CRAWL_URL, "timeout": -5}, "timeout", id="timeout-negative"),
        pytest.param({"url": CRAWL_URL, "timeout": 2.5}, "timeout", id="timeout-float"),
        pytest.param({"url": CRAWL_URL, "timeout": "5"}, "timeout", id="timeout-string"),
        pytest.param({"url": CRAWL_URL, "timeout": True}, "timeout", id="timeout-bool"),
        pytest.param({"url": CRAWL_URL, "timeout": None}, "timeout", id="timeout-null"),
        pytest.param(
            {"url": CRAWL_URL, "internalHostRegex": "["}, "internalHostRegex", id="regex-invalid"
        ),
        pytest.param(
            {"url": CRAWL_URL, "internalHostRegex": "a{4294967296}"},
            "internalHostRegex",
            id="regex-repeat-overflow",
        ),
        pytest.param(
            {"url": CRAWL_URL, "internalHostRegex": "(" * 500},
            "internalHostRegex",
            id="regex-recursion-overflow",
        ),
        pytest.param(
            {"url": CRAWL_URL, "internalHostRegex": 3}, "internalHostRegex", id="regex-not-string"
        ),
        pytest.param(
            {"url": CRAWL_URL, "includeUrlRegex": "["}, "includeUrlRegex", id="include-invalid"
        ),
        pytest.param(
            {"url": CRAWL_URL, "includeUrlRegex": "(" * 500},
            "includeUrlRegex",
            id="include-recursion-overflow",
        ),
        pytest.param(
            {"url": CRAWL_URL, "includeUrlRegex": 3}, "includeUrlRegex", id="include-not-string"
        ),
        pytest.param(
            {"url": CRAWL_URL, "excludeUrlRegex": "a{4294967296}"},
            "excludeUrlRegex",
            id="exclude-repeat-overflow",
        ),
        pytest.param(
            {"url": CRAWL_URL, "excludeUrlRegex": None}, "excludeUrlRegex", id="exclude-null"
        ),
        pytest.param({"url": CRAWL_URL, "json": True}, "json", id="unknown-property"),
    ],
)
async def test_invalid_crawl_arguments_return_tool_error_without_starting_browser(
    monkeypatch: pytest.MonkeyPatch, arguments: dict[str, Any], mentioned_argument: str
) -> None:
    session = _SpySession()
    _capture_crawl_options(monkeypatch)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("crawl", arguments)

    assert mentioned_argument in _tool_error_text(response)
    assert session.ensure_started_calls == 0


async def test_crawl_start_failure_returns_the_cli_error_without_a_result(
    no_scroll_wait: None,
) -> None:
    session = _FakeCrawlSession(_FakeCrawlPage(goto_status=404))

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("crawl", {"url": CRAWL_URL})

    assert _tool_error_text(response) == f"Crawl failed: {CRAWL_URL}: {CRAWL_URL}: http 404"
    assert session.browser.context.closed.is_set()
    assert session.close_calls == 1


async def test_crawl_timeout_before_the_crawl_starts_acquires_no_browser_slot(
    monkeypatch: pytest.MonkeyPatch, no_scroll_wait: None
) -> None:
    clock = _install_fake_clock(monkeypatch)
    validate_options = mcp_server_module.validate_options

    def slow_validate_options(command: CrawlCommand) -> CrawlOptions:
        clock.jump_past_deadline()
        return validate_options(command)

    monkeypatch.setattr(mcp_server_module, "validate_options", slow_validate_options)
    session = _FakeCrawlSession(_FakeCrawlPage())

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool(
            "crawl", {"format": "links", "url": CRAWL_URL, "timeout": 1}
        )

    result = _assert_json_success(response)
    assert result["structuredContent"] == {"links": [], "timedOut": True}
    assert session.ensure_started_calls == 0
    assert session.close_calls == 1


async def test_crawl_timeout_before_the_start_url_is_resolved_returns_no_links(
    monkeypatch: pytest.MonkeyPatch, no_scroll_wait: None
) -> None:
    clock = _install_fake_clock(monkeypatch)
    session = _FakeCrawlSession(_FakeCrawlPage(), on_ensure_started=clock.jump_past_deadline)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool(
            "crawl", {"format": "links", "url": CRAWL_URL, "timeout": 1}
        )

    result = _assert_json_success(response)
    assert result["structuredContent"] == {"links": [], "timedOut": True}
    assert session.ensure_started_calls == 1
    assert session.browser.new_context_calls == 0
    assert session.close_calls == 1


async def test_crawl_timeout_waiting_for_robots_does_not_collect_an_unchecked_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mcp_server_module, "MCP_CRAWL_TIMEOUT_SEC", HARD_TIMEOUT_SEC)
    entered = asyncio.Event()

    async def wait_for_rules(*args: Any) -> None:
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(httpx.AsyncClient, "get", wait_for_rules)
    page = _FakeCrawlPage()
    session = _FakeCrawlSession(page)
    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("crawl", {"url": CRAWL_URL, "respectRobots": True})

    result = _assert_json_success(response)
    assert entered.is_set()
    assert result["structuredContent"] == {"links": [], "pages": [], "timedOut": True}
    assert not page.goto_entered.is_set()
    assert session.browser.context.closed.is_set()


async def test_crawl_timeout_during_crawl_delay_keeps_only_allowed_links(
    monkeypatch: pytest.MonkeyPatch, no_scroll_wait: None
) -> None:
    monkeypatch.setattr(mcp_server_module, "MCP_CRAWL_TIMEOUT_SEC", HARD_TIMEOUT_SEC)
    rules = httpx.Response(200, text="User-agent: *\nDisallow: /b\nCrawl-delay: 60")
    monkeypatch.setattr(httpx.AsyncClient, "get", AsyncMock(return_value=rules))
    robots = crawl_module.Robots()
    monkeypatch.setattr(crawl_module, "Robots", lambda **kwargs: robots)
    page = _FakeCrawlPage(links=CRAWL_LINKS, on_goto=lambda: robots.record_page_start(CRAWL_URL))
    second = _FakeCrawlPage()
    session = _FakeCrawlSession(page, second)
    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("crawl", {"url": CRAWL_URL, "respectRobots": True})

    result = _assert_json_success(response)
    assert result["structuredContent"] == {
        "links": CRAWL_RECORDS[:1],
        "pages": [{"url": CRAWL_URL, "body": f"- URL: {CRAWL_URL}"}],
        "timedOut": True,
    }
    assert not second.goto_entered.is_set()
    assert session.browser.context.closed.is_set()


async def test_crawl_timeout_mid_page_returns_the_links_collected_so_far(
    monkeypatch: pytest.MonkeyPatch, no_scroll_wait: None
) -> None:
    clock = _install_fake_clock(monkeypatch)

    def jump_after_initial_collection(expression: str) -> None:
        if expression == "document.documentElement?.scrollHeight":
            clock.jump_past_deadline()

    page = _FakeCrawlPage(
        links=CRAWL_LINKS[:1],
        late_links=CRAWL_LINKS[1:],
        on_evaluate=jump_after_initial_collection,
    )
    session = _FakeCrawlSession(page)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool(
            "crawl", {"format": "links", "url": CRAWL_URL, "timeout": 1}
        )

    result = _assert_json_success(response)
    assert result["structuredContent"] == {
        "links": CRAWL_RECORDS[:1],
        "timedOut": True,
    }
    assert page.scrolled is False
    assert session.browser.context.closed.is_set()
    assert session.close_calls == 1


ALL_CRAWL_LINKS = [*CRAWL_LINKS, "https://example.test/c", "https://example.test/d"]


@pytest.mark.parametrize(
    ("timeout_sec", "expected_content"),
    [
        pytest.param(
            1,
            {"links": CRAWL_RECORDS, "timedOut": True},
            id="timeout-shorter-than-elapsed-time",
        ),
        pytest.param(
            3,
            {
                "links": [
                    {"url": url, "text": "label", "found_on": source}
                    for source in [CRAWL_URL, *ALL_CRAWL_LINKS]
                    for url in ALL_CRAWL_LINKS
                ],
            },
            id="timeout-longer-than-elapsed-time",
        ),
    ],
)
async def test_crawl_collects_no_links_after_the_timeout_given_in_seconds(
    monkeypatch: pytest.MonkeyPatch,
    no_scroll_wait: None,
    timeout_sec: int,
    expected_content: dict[str, Any],
) -> None:
    clock = _install_fake_clock(monkeypatch)
    page = _FakeCrawlPage()
    page.links = _LinksAdvancingClock(ALL_CRAWL_LINKS, clock, after=2, by=2.0)
    session = _FakeCrawlSession(page)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool(
            "crawl", {"format": "links", "url": CRAWL_URL, "timeout": timeout_sec}
        )

    result = _assert_json_success(response)
    assert result["structuredContent"] == expected_content
    assert clock.now - 1_000.0 == 2.0
    assert session.browser.context.closed.is_set()
    assert session.close_calls == 1


async def test_crawl_timeout_between_pages_keeps_the_next_page_unvisited(
    monkeypatch: pytest.MonkeyPatch, no_scroll_wait: None
) -> None:
    clock = _install_fake_clock(monkeypatch)
    height_reads = 0

    def jump_after_the_first_page(expression: str) -> None:
        nonlocal height_reads
        if expression.startswith("() => [document.documentElement?.scrollHeight"):
            height_reads += 1
            if height_reads == 2:
                clock.jump_past_deadline()

    second = _FakeCrawlPage(links=["https://example.test/second"])
    session = _FakeCrawlSession(
        _FakeCrawlPage(links=CRAWL_LINKS, on_evaluate=jump_after_the_first_page), second
    )

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool(
            "crawl", {"format": "links", "url": CRAWL_URL, "timeout": 1}
        )

    result = _assert_json_success(response)
    assert result["structuredContent"] == {
        "links": CRAWL_RECORDS,
        "timedOut": True,
    }
    assert second.goto_entered.is_set() is False
    assert session.browser.context.closed.is_set()
    assert session.close_calls == 1


async def test_crawl_timeout_while_registering_routes_omits_the_resolved_start_url(
    monkeypatch: pytest.MonkeyPatch, no_scroll_wait: None
) -> None:
    monkeypatch.setattr(mcp_server_module, "MCP_CRAWL_TIMEOUT_SEC", HARD_TIMEOUT_SEC)
    page = _FakeCrawlPage(links=CRAWL_LINKS)
    session = _FakeCrawlSession(page, route_resume=asyncio.Event())

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("crawl", {"format": "links", "url": CRAWL_URL})

    result = _assert_json_success(response)
    assert session.browser.context.route_entered.is_set()
    assert result["structuredContent"] == {"links": [], "timedOut": True}
    assert page.goto_entered.is_set() is False
    assert session.browser.context.closed.is_set()
    assert session.close_calls == 1


async def test_crawl_default_timeout_covers_the_whole_call_and_returns_partial_links(
    monkeypatch: pytest.MonkeyPatch, no_scroll_wait: None
) -> None:
    assert mcp_server_module.MCP_CRAWL_TIMEOUT_SEC == 3600.0
    monkeypatch.setattr(mcp_server_module, "MCP_CRAWL_TIMEOUT_SEC", HARD_TIMEOUT_SEC)
    second = _FakeCrawlPage(resume=asyncio.Event())
    session = _FakeCrawlSession(_FakeCrawlPage(links=CRAWL_LINKS), second)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("crawl", {"format": "links", "url": CRAWL_URL})

    result = _assert_json_success(response)
    assert result["structuredContent"] == {
        "links": CRAWL_RECORDS,
        "timedOut": True,
    }
    assert second.goto_entered.is_set()
    assert session.browser.context.closed.is_set()
    assert session.close_calls == 1


async def test_crawl_timeout_while_waiting_for_a_slot_returns_no_links_without_connecting(
    monkeypatch: pytest.MonkeyPatch, three_cli_slots: None, connect: AsyncMock
) -> None:
    monkeypatch.setattr(mcp_server_module, "MCP_CRAWL_TIMEOUT_SEC", HARD_TIMEOUT_SEC)
    async with serve.browser_slot(), _McpTestClient(McpToolRuntime()) as client:
        response = await client.call_tool("crawl", {"format": "links", "url": CRAWL_URL})

    assert _assert_json_success(response)["structuredContent"] == {
        "links": [],
        "timedOut": True,
    }
    connect.assert_not_awaited()


async def test_cancelled_crawl_closes_its_context_and_returns_no_result(
    no_scroll_wait: None,
) -> None:
    second = _FakeCrawlPage(resume=asyncio.Event())
    session = _FakeCrawlSession(_FakeCrawlPage(links=CRAWL_LINKS), second)
    after = _FakeCrawlSession(_FakeCrawlPage())
    sessions = iter((session, after))
    async with _McpTestClient(McpToolRuntime(session_factory=lambda: next(sessions))) as client:
        cancelled_id = client.send_tool_call("crawl", {"format": "links", "url": CRAWL_URL})
        await asyncio.wait_for(second.goto_entered.wait(), RESPONSE_TIMEOUT_SEC)
        client.notify("notifications/cancelled", {"requestId": cancelled_id, "reason": "user"})
        await client.stdout.assert_no_response(cancelled_id)
        ok_response = await client.call_tool("crawl", {"format": "links", "url": CRAWL_URL})

    assert client.stdout.find_response(cancelled_id) is None
    assert session.browser.context.closed.is_set()
    assert session.close_calls == 1
    assert _assert_json_success(ok_response)["structuredContent"] == {"links": []}
    assert after.browser.context.closed.is_set()
    assert after.close_calls == 1


async def test_unknown_tool_returns_jsonrpc_error_without_starting_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _SpySession()
    fake_search = _FakeSearch(SEARCH_RESPONSE)
    monkeypatch.setattr(mcp_server_module, "execute_search", fake_search)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("translate", {"text": "hello"})

    error = _jsonrpc_error(response)
    assert error["code"] == types.INVALID_PARAMS
    assert "translate" in error["message"]
    assert fake_search.calls == []
    assert session.ensure_started_calls == 0


@pytest.mark.parametrize(
    "params",
    [
        pytest.param({"name": "search", "arguments": "not an object"}, id="arguments-not-object"),
        pytest.param({"arguments": {"query": "x"}}, id="name-missing"),
        pytest.param({"name": 5}, id="name-not-string"),
    ],
)
async def test_malformed_tools_call_message_returns_jsonrpc_error(
    monkeypatch: pytest.MonkeyPatch,
    params: dict[str, Any],
) -> None:
    session = _SpySession()
    fake_search = _FakeSearch(SEARCH_RESPONSE)
    monkeypatch.setattr(mcp_server_module, "execute_search", fake_search)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.request("tools/call", params)

    error = _jsonrpc_error(response)
    assert error["code"] == types.INVALID_PARAMS
    assert fake_search.calls == []
    assert session.ensure_started_calls == 0


@pytest.mark.parametrize(
    "raw_line",
    [
        pytest.param(
            '{"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": []}\n', id="params-array"
        ),
        pytest.param("{not json\n", id="invalid-json"),
        pytest.param('{"jsonrpc": "1.0", "id": 7, "method": "tools/list"}\n', id="wrong-version"),
    ],
)
async def test_unparseable_line_is_answered_with_jsonrpc_error_and_session_continues(
    monkeypatch: pytest.MonkeyPatch,
    raw_line: str,
) -> None:
    session = _SpySession()
    fake_search = _FakeSearch(SEARCH_RESPONSE)
    monkeypatch.setattr(mcp_server_module, "execute_search", fake_search)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        client.stdin.send_raw(raw_line)
        response = await client.call_tool("search", {"query": "weather tokyo"})

    rejected = client.stdout.errors_without_id()
    assert [message["error"]["code"] for message in rejected] == [types.INVALID_REQUEST]
    assert rejected[0]["error"]["message"] == "Invalid Request"
    assert "id" in rejected[0] and rejected[0]["id"] is None
    _assert_success(response)
    assert fake_search.calls[0].query == "weather tokyo"


@pytest.mark.parametrize(
    ("arguments", "mentioned_argument"),
    [
        pytest.param({"query": "x", "extra": 1}, "extra", id="unknown-property"),
        pytest.param({"lang": "en"}, "query", id="query-missing"),
        pytest.param({"query": "   "}, "query", id="query-blank"),
        pytest.param({"query": 5}, "query", id="query-not-string"),
        pytest.param({"query": "x", "lang": 2}, "lang", id="lang-not-string"),
        pytest.param({"query": "x", "engine": "google"}, "engine", id="engine-not-accepted"),
        pytest.param({"query": "x", "engine": "duck"}, "engine", id="engine-short-name"),
        pytest.param({"query": "x", "engine": "Yahoo"}, "engine", id="engine-unknown"),
        pytest.param({"query": "x", "engine": None}, "engine", id="engine-null"),
    ],
)
async def test_invalid_search_arguments_return_tool_error_without_starting_browser(
    monkeypatch: pytest.MonkeyPatch,
    arguments: dict[str, Any],
    mentioned_argument: str,
) -> None:
    session = _SpySession()
    fake_search = _FakeSearch(SEARCH_RESPONSE)
    monkeypatch.setattr(mcp_server_module, "execute_search", fake_search)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("search", arguments)

    text = _tool_error_text(response)
    assert mentioned_argument in text
    assert fake_search.calls == []
    assert session.ensure_started_calls == 0


@pytest.mark.parametrize(
    ("arguments", "mentioned_argument"),
    [
        pytest.param({"url": "ftp://example.test/file"}, "url", id="scheme-not-http"),
        pytest.param({"url": "/relative/path"}, "url", id="relative-url"),
        pytest.param({"url": "example.test"}, "url", id="scheme-missing"),
        pytest.param({}, "url", id="url-missing"),
        pytest.param({"url": 7}, "url", id="url-not-string"),
        *[
            pytest.param({"url": ARTICLE_URL, "format": value}, "format", id=f"format-{index}")
            for index, value in enumerate((None, [], {}, True, "", "HTML", "links", "json"))
        ],
        pytest.param({"url": ARTICLE_URL, "noAdapters": 1}, "noAdapters", id="integer-flag"),
        pytest.param({"url": ARTICLE_URL, "noAdapters": "true"}, "noAdapters", id="string-flag"),
        pytest.param({"url": ARTICLE_URL, "noAdapters": None}, "noAdapters", id="null-flag"),
        pytest.param({"url": ARTICLE_URL, "cookies": None}, "cookies", id="null-cookies"),
        pytest.param({"url": ARTICLE_URL, "cookies": []}, "cookies", id="cookie-array"),
        pytest.param({"url": "https://example.test", "depth": 2}, "depth", id="unknown-property"),
    ],
)
async def test_invalid_fetch_arguments_return_tool_error_without_starting_browser(
    monkeypatch: pytest.MonkeyPatch,
    arguments: dict[str, Any],
    mentioned_argument: str,
) -> None:
    session = _SpySession()
    fake_fetch = _FakeFetch(FETCH_RESPONSE)
    monkeypatch.setattr(mcp_server_module, "execute_fetch", fake_fetch)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("fetch", arguments)

    text = _tool_error_text(response)
    assert mentioned_argument in text
    assert fake_fetch.urls == []
    assert session.ensure_started_calls == 0


@pytest.mark.parametrize(
    ("arguments", "mentioned_argument"),
    [
        (None, "args"),
        ({}, "args"),
        ({"args": "--help"}, "args"),
        ({"args": ["--help", 3]}, "args"),
        ({"args": ["--help", "a\0b"]}, "args"),
        ({"args": [], "cwd": "/"}, "cwd"),
    ],
)
async def test_invalid_browse_arguments_never_start_the_cli(
    monkeypatch: pytest.MonkeyPatch, arguments: dict[str, Any] | None, mentioned_argument: str
) -> None:
    spawn = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    async with _McpTestClient(McpToolRuntime()) as client:
        response = await client.call_tool("browse", arguments)

    assert mentioned_argument in _tool_error_text(response)
    spawn.assert_not_awaited()


async def test_browse_start_failure_returns_the_reason_and_keeps_the_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawn = AsyncMock(side_effect=OSError("process limit reached"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    async with _McpTestClient(McpToolRuntime()) as client:
        response = await client.call_tool("browse", {"args": ["--help"]})
        assert "process limit reached" in _tool_error_text(response)
        _assert_success(await client.request("tools/list"))
    spawn.assert_awaited_once()


async def test_browse_nonzero_exit_reports_both_streams_without_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = Mock(returncode=7, communicate=AsyncMock(return_value=(b"partial", b"session lost")))
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    async with _McpTestClient(McpToolRuntime()) as client:
        response = await client.call_tool("browse", {"args": ["-s=lost", "snapshot"]})
    text = _tool_error_text(response)
    assert "code 7" in text
    assert "stdout:\npartial" in text
    assert "stderr:\nsession lost" in text
    spawn.assert_awaited_once()


async def test_tools_call_without_arguments_is_a_tool_error_for_a_known_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_fetch = _FakeFetch(FETCH_RESPONSE)
    monkeypatch.setattr(mcp_server_module, "execute_fetch", fake_fetch)

    async with _McpTestClient(McpToolRuntime(session_factory=_SpySession)) as client:
        response = await client.call_tool("fetch")

    text = _tool_error_text(response)
    assert "url" in text
    assert fake_fetch.urls == []


async def test_session_stays_usable_after_a_tool_error(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _SpySession()
    fake_search = _FakeSearch(SEARCH_RESPONSE)
    monkeypatch.setattr(mcp_server_module, "execute_search", fake_search)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        error_response = await client.call_tool("search", {"query": "   "})
        ok_response = await client.call_tool("search", {"query": "weather tokyo"})

    _tool_error_text(error_response)
    result = _assert_success(ok_response)
    assert result["structuredContent"]["engines"] == SEARCH_RESPONSE.engines
    assert len(fake_search.calls) == 1


@pytest.mark.parametrize(
    ("tool_name", "outcome"),
    [
        pytest.param(
            "search",
            SearchFailedError(
                [
                    SearchFailure(engine="google", reason="timeout"),
                    SearchFailure(engine="startpage", reason="no results"),
                    SearchFailure(engine="duckduckgo", reason="captcha"),
                    SearchFailure(engine="bing", reason="timeout"),
                    SearchFailure(engine="brave", reason="captcha"),
                ]
            ),
            id="search-failed",
        ),
        pytest.param(
            "fetch",
            FetchFailedError([FetchFallback(backend="rss", error="http 403")]),
            id="fetch-failed",
        ),
        pytest.param(
            "search",
            BrowserLaunchError("Failed to launch browser: boom"),
            id="browser-launch-failed",
        ),
    ],
)
async def test_backend_failures_return_tool_errors_and_keep_the_session(
    monkeypatch: pytest.MonkeyPatch,
    tool_name: str,
    outcome: Exception,
) -> None:
    first, second = _SpySession(), _SpySession()
    sessions = iter((first, second))
    fake_search = _FakeSearch(outcome if tool_name == "search" else SEARCH_RESPONSE)
    fake_fetch = _FakeFetch(outcome if tool_name == "fetch" else FETCH_RESPONSE)
    monkeypatch.setattr(mcp_server_module, "execute_search", fake_search)
    monkeypatch.setattr(mcp_server_module, "execute_fetch", fake_fetch)
    arguments = {
        "search": {"query": "weather tokyo"},
        "fetch": {"url": "https://example.test/article"},
    }

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: next(sessions))) as client:
        error_response = await client.call_tool(tool_name, arguments[tool_name])
        assert first.close_calls == 1
        fake_search.outcome = SEARCH_RESPONSE
        fake_fetch.outcome = FETCH_RESPONSE
        ok_response = await client.call_tool(tool_name, arguments[tool_name])

    assert _tool_error_text(error_response) == str(outcome)
    _assert_success(ok_response)
    assert first.close_calls == second.close_calls == 1


async def test_concurrent_searches_use_separate_connections_in_one_mcp_session(
    connect: AsyncMock,
) -> None:
    resume = asyncio.Event()
    page = _FakePage(resume=resume)
    first, second = _FakeBrowser(page), _FakeBrowser()
    connect.side_effect = [first, second]
    async with _McpTestClient(McpToolRuntime()) as client:
        first_id = client.send_tool_call("search", {"query": "first"})
        await asyncio.wait_for(page.goto_entered.wait(), RESPONSE_TIMEOUT_SEC)
        second_response = await client.call_tool("search", {"query": "second"})
        assert client.stdout.find_response(first_id) is None
        assert first.is_connected()
        assert second.closed.is_set()
        resume.set()
        first_response = await client.stdout.wait_for_response(first_id)

    assert first.closed.is_set()
    for query, response in (("first", first_response), ("second", second_response)):
        content = _assert_success(response)["structuredContent"]
        assert content["query"] == query
        assert content["engines"] == EXPECTED_ENGINES
        assert content["results"][0]["engines"] == EXPECTED_ENGINES


async def test_fifth_call_waits_for_a_shared_slot_and_spends_its_timeout_budget(
    monkeypatch: pytest.MonkeyPatch,
    blocking_search: _BlockingSearch,
    three_cli_slots: None,
    connect: AsyncMock,
) -> None:
    clock = _install_fake_clock(monkeypatch)
    async with _McpTestClient(McpToolRuntime()) as client:
        first_id = client.send_tool_call("search", {"query": "first"})
        await asyncio.wait_for(blocking_search.first_call_started.wait(), RESPONSE_TIMEOUT_SEC)
        waiting_id = client.send_tool_call("search", {"query": "waiting"})
        await asyncio.wait_for(blocking_search.waiting.wait(), RESPONSE_TIMEOUT_SEC)
        await client.stdout.assert_no_response(waiting_id)
        assert connect.await_count == 1
        assert [call.query for call in blocking_search.calls] == ["first"]
        clock.now += 20
        blocking_search.release.set()
        _assert_success(await client.stdout.wait_for_response(first_id))
        _assert_success(await client.stdout.wait_for_response(waiting_id))

    first, waiting = blocking_search.calls
    assert first.remaining_budget_sec == 300
    assert waiting.query == "waiting"
    assert waiting.remaining_budget_sec == 280
    assert connect.await_count == 2


async def test_timeout_while_waiting_for_a_slot_does_not_connect(
    blocking_search: _BlockingSearch,
    three_cli_slots: None,
    connect: AsyncMock,
) -> None:
    async with serve.browser_slot(), _McpTestClient(McpToolRuntime(timeout_sec=0.1)) as client:
        response = await client.call_tool("search", {"query": "waiting"})

    assert _tool_error_text(response) == "timeout: the tool call did not finish within 0.1s"
    assert blocking_search.cancelled == {"waiting"}
    assert blocking_search.calls == []
    connect.assert_not_awaited()


async def test_cancelled_waiting_call_returns_no_result_and_keeps_the_running_call(
    blocking_search: _BlockingSearch,
    three_cli_slots: None,
    connect: AsyncMock,
) -> None:
    async with _McpTestClient(McpToolRuntime()) as client:
        first_id = client.send_tool_call("search", {"query": "first"})
        await asyncio.wait_for(blocking_search.first_call_started.wait(), RESPONSE_TIMEOUT_SEC)
        waiting_id = client.send_tool_call("search", {"query": "waiting"})
        await asyncio.wait_for(blocking_search.waiting.wait(), RESPONSE_TIMEOUT_SEC)
        client.notify("notifications/cancelled", {"requestId": waiting_id, "reason": "user"})
        await client.stdout.assert_no_response(waiting_id)
        assert blocking_search.cancelled == {"waiting"}
        blocking_search.release.set()
        first_response = await client.stdout.wait_for_response(first_id)
        after_response = await client.call_tool("search", {"query": "after"})

    assert client.stdout.find_response(waiting_id) is None
    assert connect.await_count == 2
    assert [call.query for call in blocking_search.calls] == ["first", "after"]
    for response in (first_response, after_response):
        assert _assert_success(response)["structuredContent"] == format_search_json(SEARCH_RESPONSE)


async def test_eof_aborts_running_and_waiting_calls_and_disconnects(
    blocking_search: _BlockingSearch,
    three_cli_slots: None,
    connect: AsyncMock,
) -> None:
    browser = _FakeBrowser()
    connect.side_effect = [browser]
    async with _McpTestClient(McpToolRuntime()) as client:
        client.send_tool_call("search", {"query": "first"})
        await asyncio.wait_for(blocking_search.first_call_started.wait(), RESPONSE_TIMEOUT_SEC)
        client.send_tool_call("search", {"query": "waiting"})
        await asyncio.wait_for(blocking_search.waiting.wait(), RESPONSE_TIMEOUT_SEC)

    assert blocking_search.cancelled == {"first", "waiting"}
    assert browser.closed.is_set()
    assert connect.await_count == 1


@pytest.mark.parametrize("stop", ["cancel", "eof", "timeout"])
async def test_stopping_browse_stops_only_the_cli_group(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stop: str
) -> None:
    monkeypatch.chdir(tmp_path)
    fake_modules = tmp_path / "fake_modules"
    fake_modules.mkdir()
    monkeypatch.setenv("PYTHONPATH", str(fake_modules))
    marker = tmp_path / "started"
    (fake_modules / "playwright.py").write_text(
        textwrap.dedent("""
        import json, os, subprocess, sys, time
        from pathlib import Path

        if sys.argv[-1] == "--version":
            print("ready")
            sys.exit()

        daemon = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=sys.platform != "win32",
            creationflags=subprocess.DETACHED_PROCESS if sys.platform == "win32" else 0,
        )
        Path("pids").write_text(json.dumps([os.getppid(), os.getpid(), daemon.pid]))
        Path("pids").rename("started")
        time.sleep(30)
    """)
    )
    runtime = McpToolRuntime(timeout_sec=2 if stop == "timeout" else None)
    try:
        async with _McpTestClient(runtime) as client:
            request_id = client.send_tool_call("browse", {"args": ["--help"]})
            await _wait_for_marker(marker)
            parent, child, daemon = json.loads(marker.read_text())
            if stop == "cancel":
                client.notify("notifications/cancelled", {"requestId": request_id})
                async with asyncio.timeout(RESPONSE_TIMEOUT_SEC):
                    while is_pid_alive(parent) or is_pid_alive(child):
                        await asyncio.sleep(MARKER_POLL_INTERVAL_SEC)
                after = await client.call_tool("browse", {"args": ["--version"]})
                assert _single_text_block(_assert_success(after)).strip() == "ready"
            elif stop == "timeout":
                response = await client.stdout.wait_for_response(request_id)
                assert "timeout" in _tool_error_text(response)

        if stop == "cancel":
            assert client.stdout.find_response(request_id) is None
        elif stop == "eof":
            assert "result" not in (client.stdout.find_response(request_id) or {})
        assert not is_pid_alive(parent)
        assert not is_pid_alive(child)
        assert is_pid_alive(daemon)
    finally:
        if marker.exists():
            for pid in json.loads(marker.read_text()):
                if is_pid_alive(pid):
                    os.kill(pid, signal.SIGTERM)


async def test_api_only_fetch_succeeds_without_a_free_browser_slot(
    monkeypatch: pytest.MonkeyPatch,
    three_cli_slots: None,
    connect: AsyncMock,
) -> None:
    rss = AsyncMock(return_value=BackendOutcome(body="Feed"))
    _install_execute_fetch_overrides(monkeypatch, {"rss": rss})
    async with serve.browser_slot(), _McpTestClient(McpToolRuntime()) as client:
        response = await client.call_tool("fetch", {"url": ARTICLE_URL})

    content = _assert_success(response)["structuredContent"]
    assert content["backend"] == "RSS"
    assert content["body"] == "Feed"
    connect.assert_not_awaited()


async def test_fetch_waits_for_a_shared_slot_only_after_rss_fails(
    monkeypatch: pytest.MonkeyPatch,
    three_cli_slots: None,
    connect: AsyncMock,
) -> None:
    rss_failed = asyncio.Event()

    async def rss_attempt(route: Any, session: Any) -> BackendOutcome:
        rss_failed.set()
        raise BackendFailedError("http 403")

    _install_execute_fetch_overrides(monkeypatch, {"rss": rss_attempt})
    article = Path(__file__).parent / "fixtures/flow/article.html"
    page = _FakeFetchPage(html=article.read_text(encoding="utf-8"))
    monkeypatch.setattr(page, "wait_for_load_state", AsyncMock())
    browser = _FakeBrowser(page)
    connect.side_effect = [browser]

    async with _McpTestClient(McpToolRuntime()) as client:
        async with serve.browser_slot():
            request_id = client.send_tool_call("fetch", {"url": ARTICLE_URL})
            await asyncio.wait_for(rss_failed.wait(), RESPONSE_TIMEOUT_SEC)
            await client.stdout.assert_no_response(request_id)
            connect.assert_not_awaited()

        response = await client.stdout.wait_for_response(request_id)
        content = _assert_success(response)["structuredContent"]
        assert content["backend"] == "camoufox+trafilatura"
        assert content["fallbacks"] == [{"backend": "RSS", "error": "http 403"}]
        assert "The northern visitors arrive" in content["body"]
        connect.assert_awaited_once()
        assert browser.contexts[0].closed.is_set()
        assert browser.closed.is_set()
        async with asyncio.timeout(RESPONSE_TIMEOUT_SEC), serve.browser_slot():
            pass


async def test_failed_search_disconnects_and_releases_its_slot(
    monkeypatch: pytest.MonkeyPatch,
    connect: AsyncMock,
) -> None:
    browser = _FakeBrowser()
    connect.side_effect = [browser]
    failure = SearchFailedError([SearchFailure(engine="google", reason="timeout")])
    monkeypatch.setattr(mcp_server_module, "execute_search", _FakeSearch(failure))
    async with _McpTestClient(McpToolRuntime()) as client:
        response = await client.call_tool("search", {"query": "failure"})
        assert _tool_error_text(response) == str(failure)
        assert browser.closed.is_set()


async def test_runtime_defaults_to_the_spec_server_name_and_300_sec_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert mcp_server_module.MCP_SERVER_NAME == "monomi"
    assert mcp_server_module.MCP_TOOL_TIMEOUT_SEC == 300.0
    monkeypatch.setattr(mcp_server_module, "MCP_TOOL_TIMEOUT_SEC", 0.05)

    async def hanging_search(
        _session: SharedBrowserSession,
        query: str,
        *,
        lang: str | None = None,
        deadline: float | None = None,
    ) -> SearchResponse:
        await asyncio.sleep(60)
        return SEARCH_RESPONSE

    monkeypatch.setattr(mcp_server_module, "execute_search", hanging_search)

    async with _McpTestClient(McpToolRuntime(session_factory=_SpySession)) as client:
        response = await client.call_tool("search", {"query": "slow"})

    text = _tool_error_text(response)
    assert "timeout" in text
    assert "0.05s" in text


async def test_result_fixed_after_the_deadline_is_reported_as_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_search = _FakeSearch(SEARCH_RESPONSE)
    monkeypatch.setattr(mcp_server_module, "execute_search", fake_search)

    async with _McpTestClient(McpToolRuntime(session_factory=_SpySession, timeout_sec=0)) as client:
        response = await client.call_tool("search", {"query": "instant"})

    assert "timeout" in _tool_error_text(response)


async def test_search_merges_all_engines_and_closes_each_context() -> None:
    session = _FakeBrowserSession()

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("search", {"query": "weather tokyo"})

    result = _assert_success(response)
    assert result["structuredContent"]["engines"] == EXPECTED_ENGINES
    assert "errors" not in result["structuredContent"]
    assert result["structuredContent"]["results"] == [
        {
            "rank": 1,
            "title": "Google Result",
            "url": "https://example.test/google",
            "display_url": "example.test › google",
            "type": "organic",
            "snippet": "Google snippet",
            "engines": EXPECTED_ENGINES,
        }
    ]
    assert _single_text_block(result) == (
        "# weather tokyo (google, startpage, duckduckgo, bing, brave)\n\n"
        "1. [Google Result](https://example.test/google)\n   Google snippet\n"
    )
    assert len(session.contexts) == len(EXPECTED_ENGINES)
    assert all(context.closed.is_set() for context in session.contexts)
    assert session.ensure_started_calls == 1
    assert session.restart_calls == 0


@pytest.mark.parametrize("operation", ["goto", "content"])
async def test_search_retries_only_the_disconnected_engine_on_a_new_browser(operation: str) -> None:
    disconnect = TargetClosedError("Target page, context or browser has been closed")
    page = (
        _FakePage(goto_error=disconnect)
        if operation == "goto"
        else _FakePage(content_error=disconnect)
    )
    session = _FakeBrowserSession(page)
    original_contexts = session.contexts

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("search", {"query": "weather tokyo"})

    content = _assert_success(response)["structuredContent"]
    assert "errors" not in content
    assert content["engines"] == EXPECTED_ENGINES
    assert content["results"][0]["url"] == "https://example.test/google"
    assert content["results"][0]["engines"] == EXPECTED_ENGINES
    assert session.ensure_started_calls == 1
    assert session.restart_calls == 1
    assert len(original_contexts) == len(EXPECTED_ENGINES)
    assert len(session.contexts) == 1
    assert session.contexts[0].page.url == page.url
    assert all(context.closed.is_set() for context in original_contexts + session.contexts)


@pytest.mark.parametrize(
    ("restart_error", "reason"),
    [
        (TimeoutError(), "timeout"),
        (OSError("boom"), "error: Failed to launch browser: boom"),
    ],
)
async def test_search_restart_failure_preserves_other_engines(
    restart_error: Exception, reason: str
) -> None:
    session = _FakeBrowserSession(
        _FakePage(goto_error=TargetClosedError("Target page, context or browser has been closed")),
        restart_error=restart_error,
    )

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("search", {"query": "weather tokyo"})

    content = _assert_success(response)["structuredContent"]
    assert content["errors"] == [{"engine": "google", "reason": reason}]
    assert content["engines"] == ["startpage", "duckduckgo", "bing", "brave"]
    assert content["results"][0]["engines"] == content["engines"]
    assert content["results"][0]["title"] == "Startpage Result"
    assert session.restart_calls == 1
    assert len(session.contexts) == len(EXPECTED_ENGINES)
    assert all(context.closed.is_set() for context in session.contexts)


async def test_timeout_closes_all_search_contexts_and_releases_the_connection(
    three_cli_slots: None,
    connect: AsyncMock,
) -> None:
    browser = _FakeBrowser(*(_FakePage(resume=asyncio.Event()) for _ in EXPECTED_ENGINES))
    next_browser = _FakeBrowser()
    connect.side_effect = [browser, next_browser]

    async with _McpTestClient(McpToolRuntime(timeout_sec=0.5)) as client:
        timed_out_response = await client.call_tool("search", {"query": "slow"})
        assert "timeout" in _tool_error_text(timed_out_response)
        assert len(browser.contexts) == len(EXPECTED_ENGINES)
        assert all(
            context.closed.is_set() and not context.close_interrupted
            for context in browser.contexts
        )
        assert browser.closed.is_set()
        ok_response = await client.call_tool("search", {"query": "fast"})

    assert _assert_success(ok_response)["structuredContent"]["engines"] == EXPECTED_ENGINES
    assert connect.await_count == 2
    assert next_browser.closed.is_set()


async def test_cancel_closes_all_parallel_search_contexts_and_keeps_the_session(
    three_cli_slots: None,
    connect: AsyncMock,
) -> None:
    pages = [_FakePage(resume=asyncio.Event()) for _ in EXPECTED_ENGINES]
    browser, next_browser = _FakeBrowser(*pages), _FakeBrowser()
    connect.side_effect = [browser, next_browser]

    async with _McpTestClient(McpToolRuntime()) as client:
        cancelled_request_id = client.send_tool_call("search", {"query": "cancelled"})
        async with asyncio.timeout(RESPONSE_TIMEOUT_SEC):
            await asyncio.gather(*(page.goto_entered.wait() for page in pages))
        assert {urlsplit(page.url).netloc for page in pages} == set(SEARCH_HTML_BY_HOST)
        client.notify(
            "notifications/cancelled", {"requestId": cancelled_request_id, "reason": "user"}
        )
        async with asyncio.timeout(RESPONSE_TIMEOUT_SEC):
            await asyncio.gather(*(context.closed.wait() for context in browser.contexts))
        await client.stdout.assert_no_response(cancelled_request_id)
        assert len(browser.contexts) == len(EXPECTED_ENGINES)
        assert not any(context.close_interrupted for context in browser.contexts)
        assert browser.closed.is_set()
        ok_response = await client.call_tool("search", {"query": "after"})

    assert _assert_success(ok_response)["structuredContent"]["engines"] == EXPECTED_ENGINES
    assert connect.await_count == 2
    assert next_browser.closed.is_set()


def _install_fake_clock(monkeypatch: pytest.MonkeyPatch) -> _FakeClock:
    clock = _FakeClock()
    monkeypatch.setattr(signals_module, "_monotonic_clock", clock)
    return clock


def _install_execute_fetch_overrides(
    monkeypatch: pytest.MonkeyPatch,
    overrides: Mapping[BackendName, BackendHandler],
) -> None:
    real_execute_fetch = runner_module.execute_fetch

    async def execute_fetch_with_overrides(
        url: str,
        *,
        session: SharedBrowserSession | None = None,
        no_adapters: bool = False,
        html: bool = False,
        cookies: list[StorageStateCookie] | None = None,
        backend_overrides: Mapping[BackendName, BackendHandler] | None = None,
        deadline: float | None = None,
    ) -> FetchResponse:
        merged_overrides = {**overrides, **(backend_overrides or {})}
        return await real_execute_fetch(
            url,
            session=session,
            no_adapters=no_adapters,
            html=html,
            cookies=cookies,
            backend_overrides=merged_overrides,
            deadline=deadline,
        )

    monkeypatch.setattr(mcp_server_module, "execute_fetch", execute_fetch_with_overrides)


@pytest.mark.parametrize(
    "first_page_html",
    [
        pytest.param(SEARCH_CAPTCHA_HTML, id="retry-not-started"),
        pytest.param(EMPTY_HTML, id="next-engine-not-started"),
    ],
)
async def test_search_clock_passing_the_default_deadline_mid_attempt_starts_no_further_attempt(
    monkeypatch: pytest.MonkeyPatch,
    first_page_html: str,
) -> None:
    clock = _install_fake_clock(monkeypatch)
    monkeypatch.setattr(search_module, "RESULT_WAIT_TIMEOUT_SEC", 0.05)
    session = _FakeBrowserSession(_FakePage(html=first_page_html, on_goto=clock.jump_past_deadline))

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("search", {"query": "weather tokyo"})

    assert _tool_error_text(response) == DEFAULT_TIMEOUT_MESSAGE
    assert len(session.contexts) == 1
    assert session.contexts[0].closed.is_set() is True
    assert session.restart_calls == 0


async def test_fetch_clock_passing_the_default_deadline_in_the_first_backend_starts_no_next_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _install_fake_clock(monkeypatch)
    session = _FakeBrowserSession()
    camoufox_calls: list[str] = []

    async def rss_attempt(route: Any, _session: Any) -> BackendOutcome:
        clock.jump_past_deadline()
        raise BackendFailedError("http 403")

    async def camoufox_attempt(route: Any, _session: Any) -> BackendOutcome:
        camoufox_calls.append(route.input_url)
        return BackendOutcome(body="body")

    _install_execute_fetch_overrides(
        monkeypatch, {"rss": rss_attempt, "camoufox": camoufox_attempt}
    )

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("fetch", {"url": ARTICLE_URL})

    assert _tool_error_text(response) == DEFAULT_TIMEOUT_MESSAGE
    assert camoufox_calls == []
    assert session.contexts == []


async def test_fetch_clock_passing_the_default_deadline_in_a_camoufox_attempt_starts_no_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _install_fake_clock(monkeypatch)
    session = _FakeBrowserSession(
        _FakeFetchPage(html=CLOUDFLARE_HTML, on_goto=clock.jump_past_deadline)
    )

    async def rss_attempt(route: Any, _session: Any) -> BackendOutcome:
        raise BackendFailedError("http 403")

    _install_execute_fetch_overrides(monkeypatch, {"rss": rss_attempt})

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("fetch", {"url": ARTICLE_URL})

    assert _tool_error_text(response) == DEFAULT_TIMEOUT_MESSAGE
    assert len(session.contexts) == 1
    assert session.contexts[0].closed.is_set() is True
    assert session.restart_calls == 0


async def test_search_clock_passing_the_default_deadline_during_browser_launch_opens_no_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _install_fake_clock(monkeypatch)
    session = _FakeBrowserSession(_FakePage(), on_ensure_started=clock.jump_past_deadline)

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("search", {"query": "weather tokyo"})

    assert _tool_error_text(response) == DEFAULT_TIMEOUT_MESSAGE
    assert session.ensure_started_calls == 1
    assert session.contexts == []


async def test_search_clock_passing_the_default_deadline_before_browser_restart_restarts_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _install_fake_clock(monkeypatch)
    page = _FakePage(
        goto_error=TargetClosedError("Target page, context or browser has been closed"),
        on_goto=clock.jump_past_deadline,
    )
    session = _FakeBrowserSession(page, _FakePage())

    async with _McpTestClient(McpToolRuntime(session_factory=lambda: session)) as client:
        response = await client.call_tool("search", {"query": "weather tokyo"})

    assert _tool_error_text(response) == DEFAULT_TIMEOUT_MESSAGE
    assert session.restart_calls == 0
    assert len(session.contexts) == 1
    assert session.contexts[0].closed.is_set() is True


_CHILD_SCRIPT = textwrap.dedent(
    """
    import asyncio
    import sys
    from pathlib import Path

    import monomi.mcp_server as mcp_server

    marker_dir = Path(sys.argv[1])


    class SpySession(mcp_server.SharedBrowserSession):
        async def ensure_started(self):
            marker_dir.joinpath("browser-started").write_text("x")

        async def close(self):
            marker_dir.joinpath("browser-closed").write_text("x")
            return ["Failed to stop Xvfb on display :99 (pid 1): process did not exit"]


    async def blocking_search(session, query, *, lang=None, deadline=None):
        await session.ensure_started()
        marker_dir.joinpath("call-started").write_text("x")
        try:
            await asyncio.sleep(3600)
        finally:
            marker_dir.joinpath("call-aborted").write_text("x")


    mcp_server.execute_search = blocking_search
    runtime = mcp_server.McpToolRuntime(session_factory=SpySession)
    raise SystemExit(asyncio.run(mcp_server.run_mcp_server(runtime=runtime)))
    """
)


async def _start_blocked_mcp_child(marker_dir: Path) -> asyncio.subprocess.Process:
    marker_dir.mkdir(parents=True)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _CHILD_SCRIPT,
        str(marker_dir),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    await _send_json(
        process, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": INITIALIZE_PARAMS}
    )
    await _send_json(process, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    await _send_json(
        process,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "search", "arguments": {"query": "q"}},
        },
    )
    await _wait_for_marker(marker_dir / "call-started")
    return process


async def _send_json(process: asyncio.subprocess.Process, message: dict[str, Any]) -> None:
    assert process.stdin is not None
    process.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
    await process.stdin.drain()


async def _wait_for_marker(path: Path) -> None:
    deadline = time.monotonic() + CHILD_TIMEOUT_SEC
    while not path.exists():
        remaining_sec = deadline - time.monotonic()
        assert remaining_sec > 0, f"{path.name} marker was not written in time"
        await asyncio.sleep(MARKER_POLL_INTERVAL_SEC)


async def _assert_serving_with_open_stdin(process: asyncio.subprocess.Process) -> None:
    await asyncio.sleep(CHILD_LIVENESS_WAIT_SEC)
    assert process.returncode is None
    assert process.stdin is not None
    assert process.stdin.is_closing() is False


async def _finish_child(
    process: asyncio.subprocess.Process,
) -> tuple[int, list[dict[str, Any]], str]:
    stdout_bytes, stderr_bytes = await asyncio.wait_for(
        process.communicate(), timeout=CHILD_TIMEOUT_SEC
    )
    stdout_lines = stdout_bytes.decode("utf-8").splitlines()
    messages = [json.loads(line) for line in stdout_lines]
    for message in messages:
        assert message["jsonrpc"] == "2.0", message
    assert process.returncode is not None
    return process.returncode, messages, stderr_bytes.decode("utf-8")


def _marker_names(marker_dir: Path) -> set[str]:
    return {path.name for path in marker_dir.iterdir()}


_SIGNAL_EXIT_CASES = [
    pytest.param(signal.SIGINT, 130, id="sigint"),
    pytest.param(signal.SIGTERM, 143, id="sigterm"),
]
if hasattr(signal, "SIGHUP"):
    _SIGNAL_EXIT_CASES.append(pytest.param(signal.SIGHUP, 129, id="sighup"))


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows cannot deliver graceful POSIX signals to a child process",
)
@pytest.mark.parametrize(("sig", "expected_exit_code"), _SIGNAL_EXIT_CASES)
async def test_run_mcp_server_exits_with_signal_code_while_stdin_stays_open(
    tmp_path: Path,
    sig: signal.Signals,
    expected_exit_code: int,
) -> None:
    marker_dir = tmp_path / "markers"
    process = await _start_blocked_mcp_child(marker_dir)
    await _assert_serving_with_open_stdin(process)

    process.send_signal(sig)
    exit_code, _messages, stderr_text = await _finish_child(process)

    assert exit_code == expected_exit_code
    assert _marker_names(marker_dir) == {
        "browser-started",
        "call-started",
        "call-aborted",
        "browser-closed",
    }
    assert "Warning: Failed to stop Xvfb" in stderr_text


async def test_run_mcp_server_exits_zero_on_stdin_eof_after_aborting_the_call_and_closing_browser(
    tmp_path: Path,
) -> None:
    marker_dir = tmp_path / "markers"
    process = await _start_blocked_mcp_child(marker_dir)
    await _assert_serving_with_open_stdin(process)

    assert process.stdin is not None
    process.stdin.close()
    exit_code, messages, stderr_text = await _finish_child(process)

    assert exit_code == 0
    assert _marker_names(marker_dir) == {
        "browser-started",
        "call-started",
        "call-aborted",
        "browser-closed",
    }
    assert "serverInfo" in messages[0]["result"]
    assert messages[0]["result"]["serverInfo"]["name"] == "monomi"
    assert "Warning: Failed to stop Xvfb" in stderr_text
