import asyncio
import gc
import json
import re
import signal
import subprocess
import sys
import threading
import time
import weakref
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import aclosing
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, call, patch
from urllib.parse import urlsplit

import httpx
import pytest
import pytest_asyncio
from playwright.async_api import BrowserContext, Frame, Page, Route, async_playwright
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from monomi import cli, serve
from monomi.args import CrawlCommand
from monomi.browser import render
from monomi.browser.camoufox import resolve_executable_path
from monomi.browser.render import wait_for_scroll
from monomi.browser.session import BrowserDisconnectedError, SharedBrowserSession
from monomi.crawl import (
    Candidate,
    CrawlError,
    CrawlProgress,
    Depth,
    _AlreadyVisited,
    _Crawler,
    _PageVisit,
    execute_crawl,
    validate_options,
)
from monomi.fetch.camoufox_backend import fetch_via_camoufox
from monomi.fetch.types import BackendFailedError
from monomi.robots import Robots
from monomi.signals import DeadlineExceededError

type SiteResponse = tuple[int, dict[str, str], str]


class Site:
    def __init__(self) -> None:
        self.pages: dict[str, SiteResponse | Callable[[Message], SiteResponse]] = {}
        self.requests: list[tuple[str, str]] = []
        self.started: dict[str, float] = {}
        self.first_started: dict[str, float] = {}
        self.delays: dict[str, float] = {}
        self.body_delays: dict[str, float] = {}
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                site.started[self.path] = time.monotonic()
                site.first_started.setdefault(self.path, site.started[self.path])
                site.requests.append((self.headers.get("Host", ""), self.path))
                time.sleep(site.delays.get(self.path, 0))
                page = site.pages.get(self.path, (200, {}, ""))
                if isinstance(page, tuple):
                    status, headers, body = page
                else:
                    status, headers, body = page(self.headers)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                if self.path in site.body_delays:
                    self.wfile.write(b" ")
                    time.sleep(site.body_delays[self.path])
                self.wfile.write(body.encode())

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.internal = f"http://127.0.0.1:{self.server.server_port}"
        self.external = f"http://localhost:{self.server.server_port}"

    def html(self, path: str, html: str) -> None:
        self.pages[path] = (200, {"Content-Type": "text/html"}, html)

    def redirect(self, path: str, target: str) -> None:
        self.pages[path] = (302, {"Location": target}, "")


@pytest.fixture
def site() -> Iterator[Site]:
    site = Site()
    try:
        yield site
    finally:
        site.server.shutdown()
        site.server.server_close()
        site.thread.join()


@pytest_asyncio.fixture
async def browser() -> AsyncIterator[Any]:
    executable = resolve_executable_path()
    if executable is None:
        pytest.skip("Camoucat is not installed")
    async with async_playwright() as playwright:
        instance = await playwright.firefox.launch(headless=True, executable_path=executable)
        try:
            yield instance
        finally:
            await instance.close()


class LocalSession:
    def __init__(self, browser: Any) -> None:
        self.browser = browser

    async def ensure_started(self) -> None:
        pass

    async def new_context(self) -> BrowserContext:
        return await self.browser.new_context()

    async def close(self) -> list[str]:
        return []


async def crawl_result(
    browser: Any, url: str, *, progress: CrawlProgress | None = None, **kwargs: Any
) -> CrawlProgress:
    options = validate_options(CrawlCommand(url=url, **kwargs))
    return await execute_crawl(
        cast(SharedBrowserSession, LocalSession(browser)), options, progress=progress
    )


async def test_cli_omits_forbidden_start_without_a_failure(
    browser: Any, site: Site, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    site.html("/robots.txt", "User-agent: *\nDisallow: /")
    monkeypatch.setattr(
        "monomi.browser.session.SharedBrowserSession", lambda: LocalSession(browser)
    )
    command = CrawlCommand(url=site.internal, respect_robots=True)
    assert await cli._run_crawl(command) == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert json.loads(output.out) == {"links": [], "pages": []}
    assert [path for _, path in site.requests] == ["/robots.txt"]


async def test_cli_reads_a_start_redirect_to_a_robots_disallowed_url(
    browser: Any, site: Site, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    site.html("/robots.txt", "User-agent: *\nDisallow: /private")
    site.redirect("/", "/private/landing")
    site.html(
        "/private/landing",
        "<title>Landing</title><a href='/private/hidden'>hidden</a><a href='/visible'>visible</a>",
    )
    monkeypatch.setattr(
        "monomi.browser.session.SharedBrowserSession", lambda: LocalSession(browser)
    )
    command = CrawlCommand(url=site.internal, respect_robots=True, limit="1")
    assert await cli._run_crawl(command) == 0
    output = capsys.readouterr()
    assert output.err == ""
    landing = site.internal + "/private/landing"
    result = json.loads(output.out)
    assert result["links"] == [
        {"url": site.internal + "/visible", "text": "visible", "found_on": landing}
    ]
    assert [page["url"] for page in result["pages"]] == [landing]
    assert result["pages"][0]["body"].startswith(f"# Landing\n\n- URL: {landing}")
    assert [path for _, path in site.requests if path != "/favicon.ico"] == [
        "/robots.txt",
        "/",
        "/private/landing",
    ]


async def test_robots_filters_link_only_origins_and_reads_blocked_redirect_targets(
    browser: Any, site: Site, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    site.html("/robots.txt", "User-agent: *\nDisallow: /private")
    site.html(
        "/",
        f"""<a href="/private">hidden</a><a href="/alias">alias</a>
        <a href="{site.external}/private">private</a>
        <a href="{site.external}/public">external</a><a href="/next">next</a>""",
    )
    site.redirect("/alias", "/first")
    site.redirect("/first", "/private/redirect")
    site.html(
        "/private/redirect", "<a href='/private/hidden'>hidden</a><a href='/landed'>landed</a>"
    )
    site.html("/next", "<a href='/private/deep'>deep</a><a href='/ok'>ok</a>")
    monkeypatch.setattr(
        "monomi.browser.session.SharedBrowserSession", lambda: LocalSession(browser)
    )
    command = CrawlCommand(
        url=site.internal,
        respect_robots=True,
        depth="1",
        limit="3",
        format="links",
    )
    assert await cli._run_crawl(command) == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert json.loads(output.out) == {
        "links": [
            {"url": site.internal + "/alias", "text": "alias", "found_on": site.internal + "/"},
            {"url": site.external + "/public", "text": "external", "found_on": site.internal + "/"},
            {"url": site.internal + "/next", "text": "next", "found_on": site.internal + "/"},
            {
                "url": site.internal + "/landed",
                "text": "landed",
                "found_on": site.internal + "/private/redirect",
            },
            {"url": site.internal + "/ok", "text": "ok", "found_on": site.internal + "/next"},
        ]
    }
    assert [path for _, path in site.requests if path != "/favicon.ico"] == [
        "/robots.txt",
        "/",
        "/robots.txt",
        "/alias",
        "/first",
        "/private/redirect",
        "/next",
    ]
    assert [host for host, path in site.requests if path == "/robots.txt"] == [
        urlsplit(url).netloc for url in (site.internal, site.external)
    ]


def robots_visit(crawler: _Crawler, source: str, urls: list[str]) -> _PageVisit:
    links = [(url, url) for url in urls]
    page = MagicMock(evaluate=AsyncMock(return_value=(source, "", links)))
    return _PageVisit(crawler, page, Candidate(source, Depth(), None))


async def test_parallel_rules_keep_links_and_candidates_in_discovery_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = "https://first.test", "https://second.test"
    second_ready = asyncio.Event()
    requests = []

    async def get(client: httpx.AsyncClient, url: str) -> httpx.Response:
        requests.append(url)
        if url == first + "/robots.txt":
            await second_ready.wait()
            return httpx.Response(200, text="User-agent: *\nDisallow: /private")
        second_ready.set()
        return httpx.Response(404)

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    options = validate_options(
        CrawlCommand(url="https://example.com/", respect_robots=True, external_depth="1")
    )
    crawler = _Crawler(MagicMock(), options, re.compile(r"^example\.com$"))
    urls = [first + "/one", first + "/private", second + "/two", first + "/three"]
    visit = robots_visit(crawler, options.url, urls)
    async with asyncio.timeout(5):
        await visit.collect_links(Depth(), options.url)
    visit.publish()

    assert sorted(requests) == [first + "/robots.txt", second + "/robots.txt"]
    expected = [first + "/one", second + "/two", first + "/three"]
    assert [link["url"] for link in crawler.progress.link_records()] == expected
    assert [candidate.url for candidate in crawler.pending] == expected


async def test_failed_prefetch_raises_at_the_link_without_retrying(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failed = asyncio.Event()
    requests = []

    async def get(client: httpx.AsyncClient, url: str) -> httpx.Response:
        requests.append(url)
        if url == "https://first.test/robots.txt":
            await failed.wait()
        elif not failed.is_set():
            failed.set()
            raise RuntimeError("failed to read rules")
        return httpx.Response(404)

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    options = validate_options(CrawlCommand(url="https://example.com/", respect_robots=True))
    crawler = _Crawler(MagicMock(), options, re.compile(r"^example\.com$"))
    urls = ["https://first.test/before", "https://bad.test/", "https://first.test/after"]
    visit = robots_visit(crawler, options.url, urls)
    async with asyncio.timeout(5):
        with pytest.raises(RuntimeError, match="failed to read rules"):
            await visit.collect_links(Depth(), options.url)
    visit.publish()

    assert requests.count("https://bad.test/robots.txt") == 1
    assert [link["url"] for link in crawler.progress.link_records()] == urls[:1]


@pytest.mark.parametrize("time_out", [False, True])
@pytest.mark.parametrize("earlier_link", [False, True])
async def test_failed_visit_leaves_a_shared_prefetch_to_the_remaining_visit(
    monkeypatch: pytest.MonkeyPatch, time_out: bool, earlier_link: bool
) -> None:
    started = asyncio.Event()
    joined = asyncio.Event()
    release = asyncio.Event()
    closed = asyncio.Event()
    requests = []
    shared = "https://shared.test/"

    async def get(client: httpx.AsyncClient, url: str) -> httpx.Response:
        if url == "https://bad.test/robots.txt":
            await joined.wait()
            raise RuntimeError("first visit failed")
        if url == "https://earlier.test/robots.txt":
            await release.wait()
            return httpx.Response(404)
        if url == "https://last.test/robots.txt":
            joined.set()
            return httpx.Response(503)
        requests.append(url)
        if len(requests) > 1:
            return httpx.Response(503)
        started.set()
        try:
            await release.wait()
            return httpx.Response(404)
        finally:
            await asyncio.sleep(0)
            closed.set()

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    options = validate_options(CrawlCommand(url="https://example.com/", respect_robots=True))
    crawler = _Crawler(MagicMock(), options, re.compile(r"^example\.com$"))
    first = robots_visit(crawler, options.url, ["https://bad.test/", shared + "first"])
    expected = [shared + "second"]
    if earlier_link:
        expected.insert(0, "https://earlier.test/")
    second = robots_visit(crawler, options.url + "next", [*expected, "https://last.test/"])
    load_rules = crawler.robots.load_rules

    async def load(url: str) -> None:
        if url == shared + "second" and not earlier_link:
            joined.set()
        await load_rules(url)

    monkeypatch.setattr(crawler.robots, "load_rules", load)
    async with asyncio.timeout(5), aclosing(crawler.robots):
        owner = asyncio.create_task(first.collect_links(Depth(), options.url))
        await started.wait()
        waiter = asyncio.create_task(second.collect_links(Depth(), second.candidate.url))
        with pytest.raises(RuntimeError, match="first visit failed"):
            await owner
        assert not closed.is_set()
        if time_out:
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0):
                    await waiter
        else:
            release.set()
            await waiter
            second.publish()
            assert [link["url"] for link in crawler.progress.link_records()] == expected

    assert closed.is_set()
    assert requests == [shared + "robots.txt"]


@pytest.mark.parametrize("missing_file", [True, False])
async def test_prefetch_preserves_the_original_diagnostic(
    monkeypatch: pytest.MonkeyPatch, missing_file: bool
) -> None:
    class RuleError(RuntimeError):
        def __init__(self, *, reason: str) -> None:
            super().__init__(reason)

    failure = (
        FileNotFoundError(2, "not found", "/missing/ca.pem")
        if missing_file
        else RuleError(reason="rules unavailable")
    )
    failed = asyncio.Event()

    async def get(client: httpx.AsyncClient, url: str) -> httpx.Response:
        if url == "https://first.test/robots.txt":
            await failed.wait()
            return httpx.Response(404)
        failed.set()
        raise failure

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    options = validate_options(CrawlCommand(url="https://example.com/", respect_robots=True))
    crawler = _Crawler(MagicMock(), options, re.compile(r"^example\.com$"))
    visit = robots_visit(crawler, options.url, ["https://first.test/", "https://bad.test/"])
    async with asyncio.timeout(5):
        with pytest.raises((FileNotFoundError, RuntimeError)) as error:
            await visit.collect_links(Depth(), options.url)
    assert str(error.value) == str(failure)


async def test_failed_prefetch_does_not_retain_visits_or_grow_tracebacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failed = asyncio.Event()

    async def get(client: httpx.AsyncClient, url: str) -> httpx.Response:
        if url == "https://first.test/robots.txt":
            await failed.wait()
            return httpx.Response(404)
        failed.set()
        raise RuntimeError("failed to read rules")

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    options = validate_options(CrawlCommand(url="https://example.com/", respect_robots=True))
    crawler = _Crawler(MagicMock(), options, re.compile(r"^example\.com$"))

    async def attempt() -> tuple[weakref.ReferenceType[_PageVisit], int]:
        visit = robots_visit(crawler, options.url, ["https://first.test/", "https://bad.test/"])
        with pytest.raises(RuntimeError, match="failed to read rules") as error:
            await visit.collect_links(Depth(), options.url)
        crawler.visits.pop(visit.page)
        return weakref.ref(visit), len(error.traceback)

    async with asyncio.timeout(5):
        attempts = [await attempt() for _ in range(3)]
    await asyncio.sleep(0)
    gc.collect()
    assert attempts[1][1] == attempts[2][1]
    assert all(visit() is None for visit, _ in attempts)


async def test_large_same_origin_snapshot_allows_progress_before_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0.0
    monkeypatch.setattr("monomi.signals._monotonic_clock", lambda: now)

    class TimedLinks(list[tuple[str, str]]):
        def __iter__(self) -> Iterator[tuple[str, str]]:
            nonlocal now
            for link in super().__iter__():
                now += 0.001
                yield link

    async def get(client: httpx.AsyncClient, url: str) -> httpx.Response:
        await asyncio.sleep(0)
        return httpx.Response(404)

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    options = validate_options(CrawlCommand(url="https://example.com/", respect_robots=True))
    crawler = _Crawler(MagicMock(), options, re.compile(r"^example\.com$"), deadline=1.0)
    links = TimedLinks((f"https://other.test/{i}", "link") for i in range(2000))
    page = MagicMock(evaluate=AsyncMock(return_value=(options.url, "", links)))
    visit = _PageVisit(crawler, page, Candidate(options.url, Depth(), None))
    with pytest.raises(DeadlineExceededError):
        await visit.collect_links(Depth(), options.url)
    visit.publish()

    collected = [link["url"] for link in crawler.progress.link_records()]
    assert 0 < len(collected) < len(links)
    assert collected == [url for url, _ in links[: len(collected)]]


async def test_parallel_visits_share_rules_and_a_crawl_wide_fetch_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("monomi.robots._MAX_CONCURRENT_FETCHES", 2)
    full = asyncio.Event()
    requests = []
    active = peak = 0

    async def get(client: httpx.AsyncClient, url: str) -> httpx.Response:
        nonlocal active, peak
        requests.append(url)
        active += 1
        peak = max(peak, active)
        if active == 2:
            full.set()
        await full.wait()
        await asyncio.sleep(0)
        active -= 1
        return httpx.Response(503 if url == "https://shared.test/robots.txt" else 404)

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    options = validate_options(
        CrawlCommand(url="https://example.com/", respect_robots=True, concurrency="2")
    )
    crawler = _Crawler(MagicMock(), options, re.compile(r"^example\.com$"))
    visits = []
    for page in ("a", "b"):
        urls = [f"https://shared.test/{page}", f"https://{page}.test/1", f"https://{page}.test/2"]
        visits.append(robots_visit(crawler, options.url + page, urls))
    async with asyncio.timeout(5):
        await asyncio.gather(*(v.collect_links(Depth(), v.candidate.url) for v in visits))
    for visit in visits:
        visit.publish()

    assert peak == 2
    assert sorted(requests) == [f"https://{host}.test/robots.txt" for host in ("a", "b", "shared")]
    assert [link["url"] for link in crawler.progress.link_records()] == [
        f"https://{page}.test/{n}" for page in ("a", "b") for n in (1, 2)
    ]


@pytest.mark.parametrize("time_out", [True, False])
async def test_crawl_closes_parallel_rules_and_keeps_only_the_confirmed_prefix(
    monkeypatch: pytest.MonkeyPatch, time_out: bool
) -> None:
    timeout = asyncio.timeout(None)
    pending = set()
    started = asyncio.Event()

    async def get(client: httpx.AsyncClient, url: str) -> httpx.Response:
        if url == "https://example.com/robots.txt":
            return httpx.Response(404)
        pending.add(url)
        if len(pending) == 2:
            started.set()
            if time_out:
                timeout.reschedule(asyncio.get_running_loop().time())
        try:
            if not time_out and url == "https://slow.test/robots.txt":
                await started.wait()
                raise RuntimeError("visit failed")
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            pending.remove(url)
        raise AssertionError("Pending fetch was not cancelled")

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    options = validate_options(CrawlCommand(url="https://example.com/", respect_robots=True))
    urls = [options.url + "ok", "https://slow.test/", options.url + "later", "https://other.test/"]
    snapshot = (options.url, "", [(url, url) for url in urls])
    page = MagicMock(evaluate=AsyncMock(side_effect=[options.url, snapshot]), close=AsyncMock())
    session = AsyncMock()
    session.browser.new_context.return_value.new_page.return_value = page
    progress = CrawlProgress(format=options.format)

    async def read(visit: _PageVisit) -> None:
        await visit.collect_links(Depth(), options.url)

    monkeypatch.setattr(_PageVisit, "read", read)
    async with asyncio.timeout(5):
        with pytest.raises(TimeoutError if time_out else CrawlError):
            async with timeout:
                await execute_crawl(session, options, progress=progress)

    assert timeout.expired() is time_out
    assert started.is_set()
    assert not pending
    assert [link["url"] for link in progress.link_records()] == [options.url + "ok"]


@pytest.mark.parametrize("wait_for_close", [True, False])
async def test_crawl_deadline_stops_rules_before_a_late_redirect(
    monkeypatch: pytest.MonkeyPatch, wait_for_close: bool
) -> None:
    loop = asyncio.get_running_loop()
    loop_time = loop.time
    now = 0.0
    monkeypatch.setattr("monomi.signals._monotonic_clock", lambda: now)
    if wait_for_close:
        monkeypatch.setattr(loop, "time", lambda: loop_time() + now)
    closing = asyncio.Event()
    stopped = asyncio.Event()
    cancelled = asyncio.Event()
    requests = []

    async def respond(
        transport: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        nonlocal now
        requests.append(str(request.url))
        if request.url.host != "slow.test":
            return httpx.Response(404)
        now = 11.0
        try:
            if wait_for_close:
                await closing.wait()
            return httpx.Response(302, headers={"location": "https://late.test/robots.txt"})
        except asyncio.CancelledError:
            cancelled.set()
            raise
        finally:
            stopped.set()

    async def close() -> None:
        closing.set()
        await stopped.wait()

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    options = validate_options(CrawlCommand(url="https://example.com/", respect_robots=True))
    snapshot = (options.url, "", [("https://slow.test/", "slow")])
    page = MagicMock(evaluate=AsyncMock(side_effect=[options.url, snapshot]), close=close)
    session = AsyncMock()
    session.browser.new_context.return_value.new_page.return_value = page
    progress = CrawlProgress(format=options.format)

    async def read(visit: _PageVisit) -> None:
        await visit.collect_links(Depth(), options.url)

    monkeypatch.setattr(_PageVisit, "read", read)
    async with asyncio.timeout(15):
        with pytest.raises(TimeoutError if wait_for_close else DeadlineExceededError):
            async with asyncio.timeout(10):
                await execute_crawl(session, options, deadline=10.0, progress=progress)

    assert closing.is_set() and stopped.is_set()
    assert cancelled.is_set() is wait_for_close
    assert requests == ["https://example.com/robots.txt", "https://slow.test/robots.txt"]
    assert not progress.links


async def test_crawl_shutdown_waits_for_http_cleanup_after_the_robots_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = asyncio.get_running_loop()
    loop_time = loop.time
    now = 0.0
    monkeypatch.setattr("monomi.signals._monotonic_clock", lambda: now)
    monkeypatch.setattr(loop, "time", lambda: loop_time() + now)
    cleaning = asyncio.Event()
    release = asyncio.Event()
    closed = asyncio.Event()
    exit_client = httpx.AsyncClient.__aexit__

    async def get(client: httpx.AsyncClient, url: str) -> httpx.Response:
        nonlocal now
        now = 11.0
        await asyncio.Event().wait()
        raise AssertionError("Expected the crawl deadline to cancel the request")

    async def cleanup(client: httpx.AsyncClient, *args: Any) -> None:
        cleaning.set()
        await release.wait()
        await exit_client(client, *args)
        closed.set()

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    monkeypatch.setattr(httpx.AsyncClient, "__aexit__", cleanup)
    robots = Robots(deadline=10.0)
    async with asyncio.timeout(15):
        waiter = asyncio.create_task(robots.load_rules("https://slow.test/"))
        await cleaning.wait()
        loop.call_soon(release.set)
        await robots.aclose()
        assert closed.is_set()
        with pytest.raises(DeadlineExceededError):
            await waiter


@pytest.mark.parametrize("crawl_limit", [10.0, 60.0])
async def test_only_the_individual_robots_timeout_allows_a_link(
    monkeypatch: pytest.MonkeyPatch, crawl_limit: float
) -> None:
    loop = asyncio.get_running_loop()
    loop_time = loop.time
    now = 0.0
    monkeypatch.setattr("monomi.signals._monotonic_clock", lambda: now)
    monkeypatch.setattr(loop, "time", lambda: loop_time() + now)

    first_timeout = min(crawl_limit, 30.0)

    async def get(client: httpx.AsyncClient, url: str) -> httpx.Response:
        nonlocal now
        now = first_timeout + 1.0
        await asyncio.Event().wait()
        raise AssertionError("Expected the fetch to time out")

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    async with asyncio.timeout(first_timeout + 5), aclosing(Robots(deadline=crawl_limit)) as robots:
        if crawl_limit < 30:
            with pytest.raises(DeadlineExceededError):
                await robots.allows("https://slow.test/link")
        else:
            assert await robots.allows("https://slow.test/link")


async def test_external_redirect_to_a_robots_disallowed_url_reads_the_landing_page(
    browser: Any, site: Site
) -> None:
    site.html("/robots.txt", "User-agent: *\nDisallow: /forbidden\nDisallow: /hidden")
    site.redirect("/", site.external + "/forbidden")
    site.html(
        "/forbidden",
        "<title>Landing</title><a href='/hidden'>hidden</a><a href='/visible'>visible</a>",
    )

    result = await crawl_result(browser, site.internal, respect_robots=True, external_depth="1")

    landing = site.external + "/forbidden"
    assert [page["url"] for page in result.pages] == [landing, site.external + "/visible"]
    assert result.pages[0]["body"].startswith(f"# Landing\n\n- URL: {landing}")
    assert result.link_records() == [
        {"url": site.external + "/visible", "text": "visible", "found_on": landing}
    ]
    assert [host for host, path in site.requests if path == "/robots.txt"] == [
        urlsplit(url).netloc for url in (site.internal, site.external)
    ]


async def test_crawl_delay_applies_between_navigations_not_redirect_hops(
    browser: Any, site: Site
) -> None:
    site.html(
        "/robots.txt",
        """User-agent: monomi
        Crawl-delay: 0.25
        Crawl-delay: 0.01
        User-agent: monomi
        Crawl-delay: invalid""",
    )
    site.html("/", "<a href='/alias'>alias</a><a href='/next'>next</a>")
    site.redirect("/alias", "/second")
    site.redirect("/second", "/final")
    site.html("/final", "final")
    site.html("/next", "next")
    urls = await crawl(
        browser, site.internal, respect_robots=True, depth="1", limit="3", concurrency="2"
    )
    assert urls == [site.internal + "/alias", site.internal + "/next"]
    assert sorted(path for _, path in site.requests if path != "/favicon.ico") == [
        "/",
        "/alias",
        "/final",
        "/next",
        "/robots.txt",
        "/second",
    ]
    assert site.started["/final"] - site.started["/alias"] < 0.25
    starts = sorted(site.started[path] for path in ("/alias", "/next"))
    assert starts[1] - starts[0] >= 0.25


async def crawl(browser: Any, url: str, **kwargs: Any) -> list[str]:
    result = await crawl_result(browser, url, format="links", **kwargs)
    return [link["url"] for link in result.link_records()]


async def test_breadth_first_depth_and_rendered_links(browser: Any, site: Site) -> None:
    site.html(
        "/",
        """<a href='/one'>one</a><a href='/two'>two</a>
        <script>document.body.insertAdjacentHTML('beforeend', "<a href='/js'>js</a>")</script>""",
    )
    site.html("/one", "<a href='/deep'>deep</a>")
    site.html("/two", "<a href='/deep2'>deep2</a>")
    urls = await crawl(browser, site.internal, depth="1")
    assert urls == [site.internal + p for p in ("/one", "/two", "/js", "/deep", "/deep2")]
    assert [path for _, path in site.requests if path != "/favicon.ico"] == [
        "/",
        "/one",
        "/two",
        "/js",
    ]


async def test_html_and_svg_links_use_element_base_url_in_dom_order(
    browser: Any, site: Site
) -> None:
    site.html(
        "/",
        '<base href="/assets/"><a href="valid">valid</a>'
        '<svg><a href="other"><text>other</text></a></svg>',
    )
    progress = CrawlProgress(format="links")
    urls = await crawl(browser, site.internal, limit="1", progress=progress)
    assert urls == [
        site.internal + "/assets/valid",
        site.internal + "/assets/other",
    ]
    assert [link["text"] for link in progress.link_records()] == ["valid", "other"]


async def test_invalid_and_non_http_links_do_not_hide_valid_links(browser: Any, site: Site) -> None:
    site.html(
        "/",
        '<a href="http://[">invalid</a><a href="mailto:a@example.com">mail</a>'
        '<a href="/ok">ok</a><svg><a href="https://["><text>invalid</text></a></svg>'
        '<a href="/last">last</a>',
    )
    urls = await crawl(browser, site.internal, limit="1")
    assert urls == [site.internal + "/ok", site.internal + "/last"]


async def test_external_script_resource_can_render_a_link(browser: Any, site: Site) -> None:
    site.html("/", f"<script src='{site.external}/app.js'></script>")
    site.pages["/app.js"] = (
        200,
        {"Content-Type": "application/javascript"},
        "document.write('<a href=\"/rendered\">rendered</a>')",
    )
    urls = await crawl(browser, site.internal, limit="1")
    assert urls == [site.internal + "/rendered"]
    assert any(path == "/app.js" for _, path in site.requests)


async def test_frame_resource_renders_parent_link_and_can_auto_navigate(
    browser: Any, site: Site
) -> None:
    site.html(
        "/",
        "<script>onmessage=()=>document.body.insertAdjacentHTML('beforeend', `<a href='/ready'>ready</a>`)</script><iframe src='/frame'></iframe>",
    )
    site.html(
        "/frame",
        f"<script>location.href='{site.external}/next-frame'</script>",
    )
    site.html("/next-frame", "<script>parent.postMessage('ready','*')</script>")
    urls = await crawl(browser, site.internal, limit="1")
    assert urls == [site.internal + "/ready"]
    assert "/frame" in requested_paths(site)
    assert "/next-frame" in requested_paths(site)


async def test_external_redirect_is_read_without_following_external_links(
    browser: Any, site: Site, capsys: Any
) -> None:
    site.html("/", "<a href='/redirect'>redirect</a>")
    site.redirect("/redirect", site.external + "/middle")
    site.redirect("/middle", "/landing")
    site.html("/landing", f"<a href='/outside'>out</a><a href='{site.internal}/inside'>in</a>")

    result = await crawl_result(browser, site.internal, format="html")

    assert [page["url"] for page in result.pages] == [
        site.internal + "/",
        site.external + "/landing",
        site.internal + "/inside",
    ]
    assert [link["url"] for link in result.link_records()] == [
        site.internal + "/redirect",
        site.external + "/outside",
        site.internal + "/inside",
    ]
    assert requested_paths(site) == ["/", "/redirect", "/middle", "/landing", "/inside"]
    assert capsys.readouterr().err == ""


async def test_route_continues_allowed_main_frame_navigation_with_the_browser() -> None:
    page = MagicMock()
    frame = page.main_frame
    frame.page = page
    frame.parent_frame = None
    route = MagicMock()
    route.request.url = "https://example.com/"
    route.request.is_navigation_request.return_value = True
    route.request.frame = frame
    route.continue_ = AsyncMock()
    route.abort = AsyncMock()
    options = validate_options(CrawlCommand(url="https://example.com"))
    crawler = _Crawler(cast(BrowserContext, MagicMock()), options, re.compile(r"^example\.com$"))
    visit = _PageVisit(crawler, cast(Page, page), Candidate(options.url, Depth(), None))
    visit.record_request(route.request)

    await crawler.route(cast(Route, route))

    route.continue_.assert_awaited_once()
    route.abort.assert_not_awaited()
    assert visit.navigation_urls[route.request] == options.url


async def test_redirect_chain_counts_as_one_visit(browser: Any, site: Site) -> None:
    site.redirect("/", "/second")
    site.redirect("/second", "/final")
    site.html("/final", "<a href='/child'>child</a><a href='/other'>other</a>")

    urls = await crawl(browser, site.internal, depth="1", limit="2")

    assert urls == [site.internal + "/child", site.internal + "/other"]
    assert requested_paths(site) == ["/", "/second", "/final", "/child"]


async def test_redirects_preserve_both_depths_across_hosts(browser: Any, site: Site) -> None:
    site.html("/", "<a href='/redirect'>redirect</a>")
    site.redirect("/redirect", site.external + "/target")
    site.html("/target", f"<a href='{site.internal}/deep'>deep</a><a href='/next'>next</a>")
    site.redirect("/next", site.internal + "/back")
    site.html("/back", f"<a href='/internal'>in</a><a href='{site.external}/external'>out</a>")

    urls = await crawl(browser, site.internal, depth="1", external_depth="1")

    assert urls == [
        site.internal + "/redirect",
        site.internal + "/deep",
        site.external + "/next",
        site.internal + "/internal",
        site.external + "/external",
    ]
    assert requested_paths(site) == ["/", "/redirect", "/target", "/next", "/back"]


async def test_redirect_preserves_fragment_when_location_has_none(browser: Any, site: Site) -> None:
    site.redirect("/", "/final")
    site.html(
        "/final",
        "<script>document.write('<a href=\"/route-' + location.hash.slice(1) + '\">route</a>')</script>",
    )
    result = await crawl_result(browser, site.internal + "/#spa", limit="1", format="links")
    assert result.link_records() == [
        {
            "url": site.internal + "/route-spa",
            "text": "route",
            "found_on": site.internal + "/final#spa",
        }
    ]
    assert [path for _, path in site.requests if path != "/favicon.ico"] == ["/", "/final"]


async def test_redirect_ignores_an_excluded_intermediate_fragment_with_raw_header_bytes(
    browser: Any, site: Site
) -> None:
    site.redirect("/", "/middle#x\xa0")
    site.redirect("/middle", "/landing")
    site.html("/landing", "<a href='/middle#x'>shorter fragment</a>")

    result = await crawl_result(
        browser, site.internal, exclude_url_regex=r"/middle#x%A0$", format="html"
    )

    landings = [site.internal + "/landing#x%A0", site.internal + "/landing#x"]
    assert [page["url"] for page in result.pages] == landings
    assert result.link_records() == [
        {"url": site.internal + "/middle#x", "text": "shorter fragment", "found_on": landing}
        for landing in landings
    ]
    assert requested_paths(site) == ["/", "/middle", "/landing", "/middle", "/landing"]


async def test_only_redirect_endpoints_count_as_visited(browser: Any, site: Site) -> None:
    site.redirect("/", "/middle")
    site.redirect("/middle", "/landing")
    site.html(
        "/landing",
        "<a href='/'>start</a><a href='/middle'>middle</a><a href='/landing'>landing</a>",
    )

    result = await crawl_result(browser, site.internal, format="html")

    assert [page["url"] for page in result.pages] == [site.internal + "/landing"]
    assert requested_paths(site) == ["/", "/middle", "/landing", "/middle", "/landing"]


def test_a_visited_intermediate_url_does_not_hide_a_new_landing() -> None:
    options = validate_options(CrawlCommand(url="https://example.com/"))
    crawler = _Crawler(MagicMock(), options, re.compile(r"^example\.com$"))
    visit = _PageVisit(crawler, MagicMock(), Candidate(options.url, Depth(), None))
    source = MagicMock(url=options.url, redirected_from=None)
    middle = MagicMock(url=options.url + "middle", redirected_from=source)
    landing = options.url + "landing"
    response = MagicMock(request=MagicMock(url=landing, redirected_from=middle), status=200)
    crawler.visited.update([options.url, middle.url])

    visit.check_response(response, landing)

    assert landing in crawler.visited


@pytest.mark.parametrize(
    "location",
    [pytest.param("/final#section", id="section"), pytest.param("/final#", id="empty")],
)
async def test_redirect_replaces_the_start_fragment_with_the_location_fragment(
    browser: Any, site: Site, location: str
) -> None:
    site.redirect("/", location)
    site.html("/final", "<a href='/child'>child</a>")

    result = await crawl_result(browser, site.internal + "/#spa", limit="1", format="links")

    assert result.link_records() == [
        {"url": site.internal + "/child", "text": "child", "found_on": site.internal + location}
    ]


@pytest.mark.parametrize(
    ("changes", "idle_at", "expected_sec"),
    [
        pytest.param([], [0], 0.5, id="already-idle"),
        pytest.param([], [], 2, id="busy"),
        pytest.param([(0.3, None)], [], 2, id="missing-root-while-busy"),
        pytest.param([(0.3, None), (1.2, 2000)], [0, 1.3], 1.7, id="new-root-same-height"),
        pytest.param([(0.3, 3000), (0.7, 2500)], [0, 0, 0], 1.2, id="grow-then-shrink"),
        pytest.param([(0.3, 3000)], [0, 1.4], 1.4, id="recheck-idle-after-change"),
        pytest.param([(1.8, 3000)], [2.6], 2.6, id="idle-after-original-timeout"),
        pytest.param([(1.8, 3000), (2.5, 4000)], [], 4.5, id="busy-after-two-changes"),
        pytest.param([(1.8, 3000), (3.5, 4000)], [], 5, id="busy-at-hard-limit"),
        pytest.param([(1.8, 3000), (3.5, 4000), (4.8, 5000)], [4.9], 5, id="hard-limit"),
    ],
)
async def test_scroll_wait_uses_last_height_change(
    monkeypatch: pytest.MonkeyPatch,
    changes: list[tuple[float, int | None]],
    idle_at: list[float],
    expected_sec: float,
) -> None:
    now = 0.0
    idle_events = iter(idle_at)
    next_idle = next(idle_events, None)

    async def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    async def wait_for_load_state(state: str, timeout: float) -> None:
        nonlocal next_idle
        assert state == "networkidle"
        if next_idle is not None and next_idle <= now + timeout / 1000:
            await sleep(max(0, next_idle - now))
            next_idle = next(idle_events, None)
            return
        await sleep(timeout / 1000)
        raise PlaywrightTimeoutError("still busy")

    def height(expression: str) -> int | None:
        assert expression == "document.documentElement?.scrollHeight"
        return next((h for at, h in reversed(changes) if at <= now), 2000)

    monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: now)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    page = MagicMock()
    page.evaluate = AsyncMock(side_effect=height)
    page.wait_for_load_state = wait_for_load_state
    await wait_for_scroll(page, 2000, None)
    assert expected_sec <= now <= min(expected_sec + 0.051, 5)


async def test_scroll_wait_survives_a_document_change_during_height_poll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("monomi.browser.render.SCROLL_STEP_WAIT_SEC", 0)
    page = MagicMock(spec=Page)
    page.evaluate.side_effect = [
        PlaywrightError("Execution context was destroyed, most likely because of a navigation"),
        2000,
    ]
    await wait_for_scroll(page, 2000, None)
    assert page.evaluate.await_count == 2
    page.goto.assert_not_called()


async def test_scroll_collects_new_links_and_limit_stops_new_visits(
    browser: Any, site: Site
) -> None:
    site.html(
        "/",
        """<div style='height: 3000px'></div><a href='/first'>first</a>
        <script>addEventListener('scroll', () => {
            if (!document.querySelector('#late')) document.body.insertAdjacentHTML('beforeend',
                '<a id="late" href="/late">late</a>');
        });</script>""",
    )
    progress = CrawlProgress(format="links")
    urls = await crawl(browser, site.internal, limit="1", progress=progress)
    assert urls == [site.internal + "/first", site.internal + "/late"]
    assert progress.link_records() == [
        {"url": site.internal + "/first", "text": "first", "found_on": site.internal + "/"},
        {"url": site.internal + "/late", "text": "late", "found_on": site.internal + "/"},
    ]
    assert all(path not in ("/first", "/late") for _, path in site.requests)


async def test_scroll_waits_for_slow_lazy_load_at_page_bottom(browser: Any, site: Site) -> None:
    site.html(
        "/",
        """<div style='height: 200vh'></div>
        <script>let requested = false; addEventListener('scroll', () => {
            if (requested) return;
            requested = true;
            fetch('/late').then(response => response.text()).then(html =>
                document.body.insertAdjacentHTML('beforeend', html));
        });</script>""",
    )
    site.html("/late", """<a id="late" href="/late-link">late</a>""")
    site.delays["/late"] = 1.25
    result = await crawl_result(browser, site.internal, limit="1", format="html")
    url = site.internal + "/"
    assert result.link_records() == [
        {"url": site.internal + "/late-link", "text": "late", "found_on": url}
    ]
    (page,) = result.pages
    assert page["url"] == url
    assert '<a id="late" href="/late-link">late</a>' in page["body"]
    assert result.as_json() == {"links": result.link_records(), "pages": [page]}
    assert [path for _, path in site.requests].count("/") == 1


@pytest.mark.parametrize("command", ["fetch", "crawl"])
async def test_scroll_navigation_waits_for_the_new_document_root(
    browser: Any, site: Site, command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    evaluate = Page.evaluate
    saw_missing_root = False

    async def observe_height(page: Page, expression: str, arg: Any = None) -> Any:
        nonlocal saw_missing_root
        result = await evaluate(page, expression, arg)
        if expression == "document.documentElement?.scrollHeight" and result is None:
            saw_missing_root = True
        return result

    monkeypatch.setattr(Page, "evaluate", observe_height)
    site.html(
        "/",
        """<div style='height: 200vh'></div>
        <script>onscroll = () => location.replace('/article')</script>""",
    )
    site.html("/article", "<a href='/next'>Next article</a>")
    site.body_delays["/article"] = 1.15

    if command == "fetch":
        outcome = await fetch_via_camoufox(LocalSession(browser), site.internal, html=True)
        assert outcome.url == site.internal + "/article"
        assert "Next article" in outcome.body
    else:
        result = await crawl_result(browser, site.internal, limit="1", format="html")
        (page,) = result.pages
        assert page["url"] == site.internal + "/article"
        assert "Next article" in page["body"]
        assert result.link_records() == [
            {"url": site.internal + "/next", "text": "Next article", "found_on": page["url"]}
        ]
    assert saw_missing_root
    assert requested_paths(site) == ["/", "/article"]


@pytest.mark.parametrize("command", ["fetch", "crawl"])
async def test_scroll_waits_past_the_step_limit_for_response_and_dom_content_loaded(
    browser: Any, site: Site, command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(render, "SCROLL_MAX_WAIT_SEC", 0.2)
    site.html(
        "/",
        """<div style='height: 200vh'></div>
        <script>onscroll = () => location.replace('/article')</script>""",
    )
    site.delays["/article"] = 0.9
    site.html("/article", "<a href='/partial'>Partial</a><script defer src='/finish.js'></script>")
    site.pages["/finish.js"] = (
        200,
        {"Content-Type": "application/javascript"},
        """document.addEventListener('DOMContentLoaded', () => {
            document.body.innerHTML = '<a href="/next">Ready</a>';
        });""",
    )
    site.delays["/finish.js"] = 0.9

    if command == "fetch":
        outcome = await fetch_via_camoufox(LocalSession(browser), site.internal, html=True)
        assert outcome.url == site.internal + "/article"
        assert "Ready" in outcome.body
    else:
        result = await crawl_result(browser, site.internal, limit="1", format="html")
        (page,) = result.pages
        assert page["url"] == site.internal + "/article"
        assert "Ready" in page["body"]
        assert [link["url"] for link in result.link_records()] == [site.internal + "/next"]
    assert requested_paths(site) == ["/", "/article", "/finish.js"]


async def test_scroll_waits_for_a_new_document_without_a_network_request(
    browser: Any, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(render, "SCROLL_MAX_WAIT_SEC", 0.2)
    site.html(
        "/",
        f"""<div style='height: 200vh'></div><script>
        const html = `<a href="{site.internal}/partial">Partial</a>
            <script defer src="{site.internal}/finish.js"><\\/script>`;
        const article = new Blob([html], {{type: 'text/html'}});
        onscroll = () => location.replace(URL.createObjectURL(article));
        </script>""",
    )
    site.pages["/finish.js"] = (
        200,
        {"Content-Type": "application/javascript"},
        f"""document.body.innerHTML = '<a href="{site.internal}/next">Ready</a>';""",
    )
    site.delays["/finish.js"] = 1

    assert await crawl(browser, site.internal, limit="1") == [site.internal + "/next"]
    assert requested_paths(site) == ["/", "/finish.js"]


@pytest.mark.parametrize("command", ["fetch", "crawl"])
async def test_scroll_hash_change_does_not_extend_the_blob_deadline(
    browser: Any, site: Site, command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(render, "SCROLL_NAVIGATION_TIMEOUT_SEC", 1.0)
    site.html(
        "/",
        f"""<div style='height: 200vh'></div><script>
        const html = `<script>setTimeout(() => location.hash = 'later', 400)<\\/script>
            <script defer src="{site.internal}/finish.js"><\\/script>`;
        const article = new Blob([html], {{type: 'text/html'}});
        onscroll = () => location.replace(URL.createObjectURL(article));
        </script>""",
    )
    site.pages["/finish.js"] = (200, {"Content-Type": "application/javascript"}, "")
    site.delays["/finish.js"] = 1.2

    if command == "fetch":
        with pytest.raises(BackendFailedError, match="timeout"):
            await fetch_via_camoufox(LocalSession(browser), site.internal, html=True)
    else:
        with pytest.raises(CrawlError, match="timeout"):
            await crawl(browser, site.internal)
    assert requested_paths(site) == ["/", "/finish.js"] * 2


@pytest.mark.parametrize("command", ["fetch", "crawl"])
@pytest.mark.parametrize("destination", ["/slow", "/alias"])
async def test_scroll_blob_replaces_an_uncommitted_request(
    browser: Any, site: Site, command: str, destination: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(render, "SCROLL_MAX_WAIT_SEC", 0.15)
    monkeypatch.setattr(render, "SCROLL_NAVIGATION_TIMEOUT_SEC", 1.5)
    site.redirect("/alias", "/slow")
    site.html(
        "/",
        f"""<div style='height: 200vh'></div><script>
        const html = `<script defer src="{site.internal}/finish.js"><\\/script>`;
        const article = new Blob([html], {{type: 'text/html'}});
        onscroll = () => {{
            location.replace('{destination}');
            setTimeout(() => location.replace(URL.createObjectURL(article)), 350);
        }};
        </script>""",
    )
    site.delays["/slow"] = 2
    site.pages["/finish.js"] = (
        200,
        {"Content-Type": "application/javascript"},
        f"""document.body.innerHTML = '<a href="{site.internal}/next">Ready</a>';""",
    )
    site.delays["/finish.js"] = 0.4

    if command == "fetch":
        outcome = await fetch_via_camoufox(LocalSession(browser), site.internal, html=True)
        assert outcome.url and outcome.url.startswith("blob:")
        assert "Ready" in outcome.body
    else:
        assert await crawl(browser, site.internal, limit="1") == [site.internal + "/next"]
    redirects = ["/alias"] if destination == "/alias" else []
    assert requested_paths(site) == ["/", *redirects, "/slow", "/finish.js"]


async def test_scroll_aborting_a_request_does_not_restore_the_old_document(
    browser: Any, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(render, "SCROLL_MAX_WAIT_SEC", 0.15)
    monkeypatch.setattr(render, "SCROLL_NAVIGATION_TIMEOUT_SEC", 0.8)
    site.html(
        "/",
        """<div style='height: 200vh'></div><script>
        onscroll = () => {
            location.replace('/slow');
            setTimeout(() => window.stop(), 300);
        };
        </script>""",
    )
    site.delays["/slow"] = 1.5
    with pytest.raises(BackendFailedError, match="timeout"):
        await fetch_via_camoufox(LocalSession(browser), site.internal, html=True)
    assert requested_paths(site) == ["/", "/slow"] * 2


@pytest.mark.parametrize(
    ("status", "excluded", "reason", "attempts"),
    [(200, None, "timeout", 2), (503, None, "http 503", 1), (200, "/middle#tag$", "timeout", 2)],
)
async def test_scroll_timeout_checks_redirects_without_running_script_on_the_stalled_page(
    browser: Any,
    site: Site,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    excluded: str | None,
    reason: str,
    attempts: int,
) -> None:
    monkeypatch.setattr(render, "SCROLL_NAVIGATION_TIMEOUT_SEC", 0.5)
    site.html(
        "/",
        """<div style='height: 200vh'></div>
        <script>onscroll = () => location.replace('/alias#tag')</script>""",
    )
    site.redirect("/alias", "/middle")
    site.redirect("/middle", "/stalled")
    site.pages["/stalled"] = (
        status,
        {"Content-Type": "text/html"},
        "<script defer src='/blocked.js'></script>",
    )
    site.pages["/blocked.js"] = (200, {"Content-Type": "application/javascript"}, "")
    site.delays["/blocked.js"] = 1.5
    evaluate = Frame.evaluate

    async def reject_stalled_script(frame: Frame, expression: str, arg: Any = None) -> Any:
        assert "/stalled" not in frame.url, "the stalled document cannot execute script"
        return await evaluate(frame, expression, arg)

    monkeypatch.setattr(Frame, "evaluate", reject_stalled_script)
    with pytest.raises(CrawlError, match=reason):
        await crawl(browser, site.internal, exclude_url_regex=excluded)
    assert requested_paths(site) == ["/", "/alias", "/middle", "/stalled", "/blocked.js"] * attempts


@pytest.mark.parametrize("command", ["fetch", "crawl"])
@pytest.mark.parametrize("recovers", [False, True])
async def test_scroll_navigation_deadline_spans_documents_and_restarts_only_on_retry(
    browser: Any, site: Site, command: str, recovers: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(render, "SCROLL_MAX_WAIT_SEC", 0.2)
    monkeypatch.setattr(render, "SCROLL_NAVIGATION_TIMEOUT_SEC", 1.3)
    site.html(
        "/",
        """<a href='/first'>First</a><div style='height: 200vh'></div>
        <script>onscroll = () => location.replace('/middle')</script>""",
    )
    site.html(
        "/middle",
        """<div style='height: 200vh'></div>
        <script>onscroll = () => location.replace('/article')</script>""",
    )
    site.delays["/middle"] = 0.8
    site.html("/article", "<a href='/next'>Ready</a><script defer src='/finish.js'></script>")
    site.pages["/finish.js"] = (200, {"Content-Type": "application/javascript"}, "")
    site.delays["/finish.js"] = 0.9
    opened: list[Page] = []
    goto = Page.goto

    async def open_attempt(page: Page, url: str, **kwargs: Any) -> Any:
        if opened and recovers:
            site.delays.clear()
        opened.append(page)
        return await goto(page, url, **kwargs)

    monkeypatch.setattr(Page, "goto", open_attempt)
    if command == "fetch":
        fetch = fetch_via_camoufox(LocalSession(browser), site.internal, html=True)
        if recovers:
            outcome = await fetch
            assert outcome.url == site.internal + "/article"
            assert outcome.stage_failures == ("timeout",)
        else:
            with pytest.raises(BackendFailedError, match="timeout") as failure:
                await fetch
            assert failure.value.stage_failures == ("timeout", "timeout")
    else:
        progress = CrawlProgress(format="html")
        visit = crawl_result(browser, site.internal, limit="1", format="html", progress=progress)
        if recovers:
            result = await visit
            assert [page["url"] for page in result.pages] == [site.internal + "/article"]
        else:
            with pytest.raises(CrawlError, match="timeout"):
                await visit
            assert progress.pages == []
            assert [link["url"] for link in progress.link_records()] == [site.internal + "/first"]
    first, retry = opened
    assert first is not retry
    assert (first.context is retry.context) == (command == "crawl")
    assert requested_paths(site) == ["/", "/middle", "/article", "/finish.js"] * 2


@pytest.mark.parametrize("command", ["fetch", "crawl"])
@pytest.mark.parametrize("destination", ["/missing", "/alias"])
async def test_scroll_http_error_takes_priority_over_navigation_timeout(
    browser: Any, site: Site, command: str, destination: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(render, "SCROLL_NAVIGATION_TIMEOUT_SEC", 0.4)
    site.redirect("/alias", "/missing")
    site.html(
        "/",
        f"""<div style='height: 200vh'></div>
        <script>onscroll = () => location.replace('{destination}')</script>""",
    )
    site.pages["/missing"] = (503, {"Content-Type": "text/html"}, "Unavailable")
    site.body_delays["/missing"] = 1

    if command == "fetch":
        with pytest.raises(BackendFailedError, match="http 503"):
            await fetch_via_camoufox(LocalSession(browser), site.internal, html=True)
    else:
        with pytest.raises(CrawlError, match="http 503"):
            await crawl(browser, site.internal)
    redirects = ["/alias"] if destination == "/alias" else []
    assert requested_paths(site) == ["/", *redirects, "/missing"]


async def test_scroll_ignores_same_document_and_subframe_navigation(
    browser: Any, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(render, "SCROLL_NAVIGATION_TIMEOUT_SEC", 0.1)
    site.html(
        "/",
        """<div style='height: 200vh'></div>
        <script>addEventListener('scroll', () => {
            history.pushState({}, '', '/same#fragment');
            const frame = document.createElement('iframe');
            frame.src = '/frame';
            document.body.append(frame);
            document.body.insertAdjacentHTML('beforeend', '<a href="/next">Next</a>');
        }, {once: true})</script>""",
    )
    site.delays["/frame"] = 0.5

    assert await crawl(browser, site.internal, limit="1") == [site.internal + "/next"]
    assert requested_paths(site) == ["/", "/frame"]


async def test_crawl_stops_at_the_scroll_limit_without_a_document_root(
    browser: Any, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(render, "SCROLL_NETWORKIDLE_WAIT_SEC", 0)
    site.html("/", "<script>onload = () => document.documentElement.remove()</script>")

    async with asyncio.timeout(10):
        with patch.object(render, "wait_for_scroll", wraps=wait_for_scroll) as wait:
            result = await crawl_result(browser, site.internal, format="html")
    assert wait.await_count == 20
    assert result.pages == [{"url": site.internal + "/", "body": ""}]
    assert result.link_records() == []


@pytest.mark.parametrize("html", [True, False])
async def test_browser_fetch_scrolls_the_new_document(browser: Any, site: Site, html: bool) -> None:
    site.html("/", "<script>location.href='/article'</script>")
    site.html(
        "/article",
        """<div style="height: 200vh"></div>
        <script>
        addEventListener('scroll', () => {
            history.replaceState({}, '', '/rendered');
            const paragraph = document.createElement('p');
            paragraph.textContent = 'The article was loaded ' + 'after scrolling the page.';
            document.body.append(paragraph);
        }, {once: true});
        </script>""",
    )

    outcome = await fetch_via_camoufox(LocalSession(browser), site.internal, html=html)

    assert outcome.url == site.internal + "/rendered"
    assert "The article was loaded after scrolling the page." in outcome.body
    assert requested_paths(site) == ["/", "/article"]


@pytest.mark.parametrize("command", ["fetch", "crawl"])
async def test_automatic_navigation_to_an_http_error_fails_without_retry(
    browser: Any, site: Site, command: str
) -> None:
    site.html("/", "<script>location.replace('/missing')</script>")
    site.pages["/missing"] = (404, {"Content-Type": "text/html"}, "<a href='/leak'>leak</a>")

    if command == "fetch":
        with pytest.raises(BackendFailedError, match="http 404"):
            await fetch_via_camoufox(LocalSession(browser), site.internal, html=True)
    else:
        with pytest.raises(CrawlError, match="http 404"):
            await crawl(browser, site.internal)
    assert requested_paths(site) == ["/", "/missing"]


@pytest.mark.parametrize(
    ("excluded", "follow_child"),
    [("/alias#A$", False), ("/middle#A$", True), ("/landing#B$", True)],
)
async def test_automatic_navigation_filters_the_direct_url_before_http_redirects(
    browser: Any, site: Site, excluded: str, follow_child: bool
) -> None:
    site.html("/", "<script>location.href='/alias#A'</script>")
    site.redirect("/alias", "/middle")
    site.redirect("/middle", "/landing#B")
    site.html(
        "/landing",
        "<a href='/alias#A'>alias</a><a href='/landing#B'>landing</a><a href='/child'>child</a>",
    )

    result = await crawl_result(browser, site.internal, exclude_url_regex=excluded, format="html")

    landing = site.internal + "/landing#B"
    child = site.internal + "/child"
    expected_pages = [landing, child] if follow_child else [landing]
    assert [page["url"] for page in result.pages] == expected_pages
    assert result.link_records() == [
        {"url": site.internal + "/alias#A", "text": "alias", "found_on": landing},
        {"url": landing, "text": "landing", "found_on": landing},
        {"url": child, "text": "child", "found_on": landing},
    ]
    expected_requests = ["/", "/alias", "/middle", "/landing"] + (
        ["/child"] if follow_child else []
    )
    assert requested_paths(site) == expected_requests


@pytest.mark.parametrize(
    ("direct_host", "external_depth", "followed"),
    [
        ("internal", None, ["/inside"]),
        ("external", None, []),
        ("internal", "1", ["/inside", "/outside"]),
        ("external", "1", ["/inside"]),
    ],
)
async def test_automatic_navigation_uses_the_direct_host_for_start_depth(
    browser: Any, site: Site, direct_host: str, external_depth: str | None, followed: list[str]
) -> None:
    direct, target = (
        (site.internal, site.external)
        if direct_host == "internal"
        else (site.external, site.internal)
    )
    site.html("/", f"<script>location.href='{direct}/alias'</script>")
    site.redirect("/alias", target + "/landing")
    site.html(
        "/landing",
        f"<a href='{site.internal}/inside'>in</a><a href='{site.external}/outside'>out</a>",
    )

    urls = await crawl(browser, site.internal, depth="1", external_depth=external_depth)

    assert urls == [site.internal + "/inside", site.external + "/outside"]
    assert requested_paths(site) == ["/", "/alias", "/landing", *followed]


@pytest.mark.parametrize("direct_host", ["internal", "external"])
async def test_automatic_navigation_counts_from_the_page_that_discovered_the_candidate(
    browser: Any, site: Site, direct_host: str
) -> None:
    if direct_host == "internal":
        direct, target = site.internal, site.external
        depth, external_depth = "2", "1"
    else:
        direct, target = site.external, site.internal
        depth, external_depth = "1", "2"
    site.html("/", f"<a href='{direct}/parent'>parent</a>")
    site.html("/parent", f"<a href='{target}/script'>script</a>")
    site.html("/script", f"<script>location.href='{direct}/alias'</script>")
    site.redirect("/alias", target + "/landing")
    site.html("/landing", f"<a href='{direct}/deep'>deep</a><a href='/child'>child</a>")

    urls = await crawl(browser, site.internal, depth=depth, external_depth=external_depth)

    assert urls == [direct + "/parent", target + "/script", direct + "/deep", target + "/child"]
    assert requested_paths(site) == ["/", "/parent", "/script", "/alias", "/landing", "/child"]


async def test_automatic_navigation_skips_an_already_visited_http_landing(
    browser: Any, site: Site
) -> None:
    site.html("/", "<a href='/landing'>landing</a><a href='/script'>script</a>")
    site.html("/landing", "<title>Landing</title>")
    site.html("/script", "<script>location.href='/alias'</script>")
    site.redirect("/alias", "/landing")

    result = await crawl_result(browser, site.internal, format="html")

    assert [page["url"] for page in result.pages] == [
        site.internal + "/",
        site.internal + "/landing",
    ]
    assert requested_paths(site) == ["/", "/landing", "/script", "/alias", "/landing"]


@pytest.mark.parametrize("scope", ["external", "excluded"])
async def test_automatic_navigation_back_to_the_initial_landing_rechecks_its_scope(
    browser: Any, site: Site, scope: str
) -> None:
    if scope == "external":
        landing = site.external + "/landing"
        destination = "/landing"
        excluded = None
        expected_requests = ["/", "/landing", "/landing"]
    else:
        landing = site.internal + "/landing"
        destination = "/other"
        excluded = "/landing$"
        site.html("/other", "<script>location.replace('/landing')</script>")
        expected_requests = ["/", "/landing", "/other", "/landing"]
    site.redirect("/", landing)
    site.html(
        "/landing",
        f"""<script>
        if (!sessionStorage.returned) {{
            sessionStorage.returned = 'yes';
            location.replace('{destination}');
        }} else {{
            document.write('<a href="{site.internal}/child">child</a>');
        }}
        </script>""",
    )

    result = await crawl_result(browser, site.internal, exclude_url_regex=excluded, format="html")

    assert [page["url"] for page in result.pages] == [landing]
    assert result.link_records() == [
        {"url": site.internal + "/child", "text": "child", "found_on": landing}
    ]
    assert requested_paths(site) == expected_requests


async def test_same_document_changes_keep_the_initial_http_landing_in_scope(
    browser: Any, site: Site
) -> None:
    landing = site.external + "/landing"
    site.redirect("/", landing)
    site.html(
        "/landing",
        f"""<script>history.replaceState({{}}, '', '/visible'); location.hash = 'section';</script>
        <a href="{site.internal}/child">child</a>""",
    )

    result = await crawl_result(browser, site.internal, format="html")

    assert result.link_records() == [
        {"url": site.internal + "/child", "text": "child", "found_on": landing}
    ]
    assert requested_paths(site) == ["/", "/landing", "/child"]


@pytest.mark.parametrize("status", [204, 205, 302])
async def test_history_change_before_document_commit_keeps_the_current_document_in_scope(
    browser: Any, site: Site, status: int
) -> None:
    site.redirect("/", "/blocked")
    site.html(
        "/blocked",
        """<div style="height: 500vh"></div>
        <script>
        onscroll = () => {
            onscroll = null;
            location.replace('/alias');
            const timer = setInterval(() => {
                if (!document.cookie.includes('redirected=1')) return;
                clearInterval(timer);
                history.replaceState({}, '', '/blocked');
                document.body.insertAdjacentHTML('beforeend', '<a href="/child">child</a>');
            }, 20);
        };
        </script>""",
    )
    headers = {"Set-Cookie": "redirected=1; Path=/"}
    expected_requests = ["/", "/blocked", "/alias"]
    expected_document = "/blocked"
    if status == 302:
        headers["Location"] = "/end"
        site.delays["/end"] = 1.15
        site.pages["/end"] = (204, {}, "")
        expected_requests.append("/end")
    site.pages["/alias"] = (status, headers, "")

    result = await crawl_result(
        browser, site.internal, exclude_url_regex="/blocked$", format="html"
    )

    assert result.link_records() == [
        {"url": site.internal + "/child", "text": "child", "found_on": site.internal + "/blocked"}
    ]
    assert [page["url"] for page in result.pages] == [
        site.internal + expected_document,
        site.internal + "/child",
    ]
    assert requested_paths(site) == [*expected_requests, "/child"]


async def test_history_change_on_pagehide_does_not_consume_the_next_document_response(
    browser: Any, site: Site
) -> None:
    site.redirect("/", "/blocked")
    site.html(
        "/blocked",
        """<div style="height: 500vh"></div>
        <script>
        onpagehide = () => history.replaceState({}, '', '/blocked');
        onscroll = () => location.replace('/alias');
        </script>""",
    )
    site.redirect("/alias", "/end#final")
    site.html("/end", "<a href='/child'>child</a>")

    result = await crawl_result(
        browser, site.internal, exclude_url_regex="/blocked$", format="html"
    )

    landing = site.internal + "/end#final"
    assert [page["url"] for page in result.pages] == [landing, site.internal + "/child"]
    assert result.link_records() == [
        {"url": site.internal + "/child", "text": "child", "found_on": landing}
    ]
    assert requested_paths(site) == ["/", "/blocked", "/alias", "/end", "/child"]


async def test_redirect_status_without_location_can_be_the_landing_document(
    browser: Any, site: Site
) -> None:
    site.redirect("/", "/landing#section")
    site.pages["/landing"] = (302, {"Content-Type": "text/html"}, "<a href='/child'>child</a>")

    result = await crawl_result(browser, site.internal, limit="1", format="html")

    landing = site.internal + "/landing#section"
    assert [page["url"] for page in result.pages] == [landing]
    assert result.link_records() == [
        {"url": site.internal + "/child", "text": "child", "found_on": landing}
    ]


@pytest.mark.parametrize("respect_robots", [False, True])
async def test_automatic_navigation_observes_page_request_spacing(
    browser: Any, site: Site, respect_robots: bool
) -> None:
    site.html("/robots.txt", "User-agent: monomi\nCrawl-delay: 0.4")
    site.html("/", "<script>location.href='/article'</script>")
    site.html("/article", "<a href='/child'>child</a>")

    urls = await crawl(
        browser,
        site.internal,
        respect_robots=respect_robots,
        interval="0.1" if respect_robots else "0.4",
        limit="1",
    )

    assert site.started["/article"] - site.started["/"] >= 0.4
    assert urls == [site.internal + "/child"]


async def test_retry_reopens_the_same_redirect_in_a_new_page_within_one_visit(
    browser: Any, site: Site, capsys: Any
) -> None:
    site.redirect("/", "/landing")
    site.html(
        "/landing",
        """<body><script>
        if (localStorage.seen && !sessionStorage.seen) {
            document.body.innerHTML = '<a href="/next">next</a>';
        } else {
            localStorage.seen = sessionStorage.seen = 'yes';
            document.title = 'Just a moment...';
        }
        </script>""",
    )
    result = await crawl_result(browser, site.internal, limit="1", interval="0.4", format="html")

    assert requested_paths(site) == ["/", "/landing", "/", "/landing"]
    assert site.started["/"] - site.first_started["/"] >= 0.4
    assert [page["url"] for page in result.pages] == [site.internal + "/landing"]
    assert [link["url"] for link in result.link_records()] == [site.internal + "/next"]
    assert not capsys.readouterr().err


async def test_crawl_waits_for_an_interstitial_to_clear_before_collecting_links(
    browser: Any, site: Site
) -> None:
    site.html(
        "/",
        """<div id="sec-if-cpt-container">Powered and protected by</div>
        <a href="/leak">leak</a>
        <script>setTimeout(() => document.body.innerHTML = '<a href="/next">next</a>', 900)</script>""",
    )

    assert await crawl(browser, site.internal, limit="1") == [site.internal + "/next"]
    assert requested_paths(site) == ["/"]


async def test_interstitial_during_scroll_preserves_the_scroll_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(render, "SCROLL_NETWORKIDLE_WAIT_SEC", 0)
    options = validate_options(CrawlCommand(url="https://example.com/", format="html"))
    page = MagicMock(url=options.url)
    page.goto = AsyncMock(return_value=None)
    page.wait_for_load_state = AsyncMock()
    page.evaluate_handle = AsyncMock(return_value=AsyncMock(evaluate=AsyncMock(return_value=True)))
    page.content = AsyncMock(return_value="<body>article</body>")
    page.close = AsyncMock()
    scrolls = 0
    interstitial_shown = False

    async def evaluate(expression: str) -> Any:
        nonlocal scrolls, interstitial_shown
        if "scrollBy" in expression:
            scrolls += 1
        if "querySelectorAll" in expression:
            if scrolls == 3 and not interstitial_shown:
                interstitial_shown = True
                html = '<div id="sec-if-cpt-container">Powered and protected by</div>'
                return options.url, html, [(options.url + "leak", "leak")]
            return options.url, "", []
        if expression.startswith("() => ["):
            return [1000 + scrolls, False]
        return 1000 + scrolls

    page.evaluate = evaluate
    crawler = _Crawler(MagicMock(), options, re.compile(r"^example\.com$"))
    await crawler.run(page, options.url, None)

    assert interstitial_shown
    assert scrolls == 20
    assert not crawler.progress.links
    assert crawler.progress.pages == [{"url": options.url, "body": "<body>article</body>"}]


async def test_persistent_interstitial_fails_the_start_after_one_retry(
    browser: Any, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert render.INTERSTITIAL_WAIT_SEC == 10
    monkeypatch.setattr(render, "INTERSTITIAL_WAIT_SEC", 0.05)
    site.html("/", '<div id="sec-if-cpt-container">Powered and protected by</div>')

    with pytest.raises(CrawlError, match="captcha"):
        await crawl(browser, site.internal)
    assert requested_paths(site) == ["/", "/"]


async def test_open_failure_and_challenge_share_one_retry(
    browser: Any, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.html("/", "<title>Just a moment...</title>")
    goto = Page.goto
    attempts: list[Page] = []

    async def fail_first_open(page: Page, url: str, **kwargs: Any) -> Any:
        attempts.append(page)
        if len(attempts) == 1:
            raise PlaywrightTimeoutError("open timed out")
        return await goto(page, url, **kwargs)

    monkeypatch.setattr(Page, "goto", fail_first_open)
    with pytest.raises(CrawlError, match="captcha"):
        await crawl(browser, site.internal)
    first, second = attempts
    assert first is not second and first.context is second.context
    assert first.is_closed() and second.is_closed()


async def test_browser_disconnect_during_open_does_not_retry(
    browser: Any, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    goto = AsyncMock(side_effect=BrowserDisconnectedError("Shared browser disconnected"))
    monkeypatch.setattr(Page, "goto", goto)

    with pytest.raises(CrawlError, match="Shared browser disconnected"):
        await crawl(browser, site.internal)
    goto.assert_awaited_once()


async def test_disconnect_after_start_warns_for_remaining_visits_within_limit(
    browser: Any, site: Site, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    site.html("/", "<a href='/a'>a</a><a href='/b'>b</a><a href='/c'>c</a>")
    goto = Page.goto

    async def disconnect_on_first_link(page: Page, url: str, **kwargs: Any) -> Any:
        if url == site.internal + "/a":
            await browser.close()
        return await goto(page, url, **kwargs)

    monkeypatch.setattr(Page, "goto", disconnect_on_first_link)
    result = await crawl_result(browser, site.internal, format="html", limit="3")

    warnings = capsys.readouterr().err.splitlines()
    assert len(warnings) == 2
    assert warnings[0].startswith(f"Warning: {site.internal}/a: ")
    assert warnings[1].startswith(f"Warning: {site.internal}/b: ")
    assert [page["url"] for page in result.pages] == [site.internal + "/"]
    assert [link["url"] for link in result.link_records()] == [
        site.internal + path for path in ("/a", "/b", "/c")
    ]


async def test_http_error_before_document_commit_prevents_open_retry() -> None:
    options = validate_options(CrawlCommand(url="https://example.com/"))
    page = MagicMock()
    page.close = AsyncMock()
    response = MagicMock(frame=page.main_frame, url=options.url, status=503)
    response.request.url = options.url
    response.request.is_navigation_request.return_value = True
    response.request.redirected_from = None
    response.request.timing = {"requestStart": 0, "responseStart": 5}

    async def fail_after_response(url: str, **kwargs: Any) -> None:
        for registration in page.on.call_args_list:
            event, handler = registration.args
            if event == "response":
                handler(response)
        raise PlaywrightError("navigation failed before commit")

    page.goto = fail_after_response
    context = MagicMock()
    context.new_page = AsyncMock(side_effect=AssertionError("unexpected retry"))
    crawler = _Crawler(context, options, re.compile(r"^example\.com$"))
    with pytest.raises(CrawlError, match="http 503"):
        await crawler.run(page, options.url, None)
    context.new_page.assert_not_awaited()


@pytest.mark.parametrize("status", [403, 503])
async def test_http_error_takes_priority_over_challenge_without_retry(
    browser: Any, site: Site, status: int
) -> None:
    site.pages["/"] = (status, {"Content-Type": "text/html"}, "<title>Just a moment...</title>")
    with pytest.raises(CrawlError, match=f"http {status}"):
        await crawl(browser, site.internal)
    assert requested_paths(site) == ["/"]


@pytest.mark.parametrize("format", ["links", "html"])
async def test_scroll_does_not_publish_links_from_a_challenge(
    browser: Any, site: Site, capsys: Any, format: str
) -> None:
    site.html("/", "<a href='/article'>article</a>")
    site.html(
        "/article",
        """<a href='/before'>before</a><div style="height: 200vh"></div>
        <script>
        if (localStorage.seen) document.querySelector('a').remove();
        localStorage.seen = 'yes';
        onscroll = () => location.href = '/challenge';
        </script>""",
    )
    site.html("/challenge", "<title>Just a moment...</title><a href='/leak'>leak</a>")

    result = await crawl_result(browser, site.internal, format=format, depth="1")

    assert capsys.readouterr().err.count("captcha") == 1
    assert requested_paths(site) == ["/", "/article", "/challenge", "/article", "/challenge"]
    assert [link["url"] for link in result.link_records()] == [
        site.internal + "/article",
        site.internal + "/before",
    ]


@pytest.mark.parametrize("command", ["fetch", "crawl"])
async def test_popup_loads_but_only_the_original_tab_is_read(
    browser: Any, site: Site, command: str
) -> None:
    site.html("/", """<button onclick="window.open('/popup')">Open</button>""")
    site.html(
        "/popup",
        """<a href="/popup-link">Popup link</a>
        <script>window.opener.document.querySelector('button').textContent = 'Loaded'</script>""",
    )

    async def click(page: Page) -> None:
        await page.click("button")

    class ClickBrowser:
        async def new_context(self, **kwargs: Any) -> BrowserContext:
            context = await browser.new_context(**kwargs)
            context.once("page", lambda page: page.once("domcontentloaded", click))
            return context

    if command == "fetch":
        outcome = await fetch_via_camoufox(LocalSession(ClickBrowser()), site.internal, html=True)
        assert outcome.url == site.internal + "/"
        body = outcome.body
    else:
        result = await crawl_result(ClickBrowser(), site.internal, format="html")
        assert result.link_records() == []
        (page,) = result.pages
        assert page["url"] == site.internal + "/"
        body = page["body"]

    assert ">Loaded</button>" in body
    assert "/popup-link" not in body
    assert requested_paths(site) == ["/", "/popup"]


@pytest.mark.parametrize("command", ["fetch", "crawl"])
@pytest.mark.parametrize("from_iframe", [False, True])
async def test_window_open_can_navigate_the_current_named_tab(
    browser: Any, site: Site, command: str, from_iframe: bool
) -> None:
    script = "<script>window.open('/article', 'report')</script>"
    source = "<iframe src='/frame'></iframe>" if from_iframe else script
    site.html("/", "<script>window.name='report'</script>" + source)
    site.html("/frame", script)
    site.html("/article", "<p>Article</p>")

    if command == "fetch":
        outcome = await fetch_via_camoufox(LocalSession(browser), site.internal, html=True)
        assert outcome.url == site.internal + "/article"
    else:
        result = await crawl_result(browser, site.internal, format="html")
        assert [page["url"] for page in result.pages] == [site.internal + "/article"]
    assert requested_paths(site) == (
        ["/", "/frame", "/article"] if from_iframe else ["/", "/article"]
    )


async def test_window_open_can_navigate_an_existing_child_frame(browser: Any, site: Site) -> None:
    site.html(
        "/",
        """<iframe name="report"></iframe>
        <script>window.open('/article', 'report')</script>""",
    )
    site.html("/article", "<script>parent.document.title = 'Loaded in frame'</script>")

    result = await crawl_result(browser, site.internal, format="html")

    assert requested_paths(site) == ["/", "/article"]
    assert result.pages[0]["url"] == site.internal + "/"
    assert "<title>Loaded in frame</title>" in result.pages[0]["body"]


async def test_browser_fetch_reuses_cached_resources(browser: Any, site: Site) -> None:
    site.html(
        "/",
        """<body><script>
        (async () => {
            for (let i = 0; i < 5; i++) {
                const response = await fetch('/cached');
                document.body.append(await response.text());
            }
        })();
        </script></body>""",
    )
    site.pages["/cached"] = (200, {"Cache-Control": "public, max-age=3600"}, "cached.")

    outcome = await fetch_via_camoufox(LocalSession(browser), site.internal, html=True)

    assert "cached." * 5 in outcome.body
    assert requested_paths(site) == ["/", "/cached"]


async def test_script_navigation_follows_links_from_the_new_document(
    browser: Any, site: Site
) -> None:
    site.html("/", "<script>location.href='/article'</script>")
    site.html("/article", "<a href='/child'>child</a>")
    site.html("/child", "<p>Child</p>")

    result = await crawl_result(browser, site.internal, format="html")

    assert requested_paths(site) == ["/", "/article", "/child"]
    assert result.link_records() == [
        {"url": site.internal + "/child", "text": "child", "found_on": site.internal + "/article"}
    ]
    assert [page["url"] for page in result.pages] == [
        site.internal + "/article",
        site.internal + "/child",
    ]


async def test_about_blank_navigation_replaces_the_document(browser: Any, site: Site) -> None:
    site.html("/", "<a href='/link'>link</a><script>location.href='about:blank'</script>")
    result = await crawl_result(browser, site.internal, format="html")
    assert result.link_records() == []
    assert [page["url"] for page in result.pages] == ["about:blank"]


async def test_meta_refresh_collects_but_does_not_follow_links_from_external_document(
    browser: Any, site: Site
) -> None:
    target = site.external + "/outside"
    site.html("/", f"<meta http-equiv='refresh' content='0;url={target}'>")
    site.html("/outside", f"<a href='{site.internal}/child'>child</a>")
    result = await crawl_result(browser, site.internal, format="html")
    assert requested_paths(site) == ["/", "/outside"]
    assert result.link_records() == [
        {"url": site.internal + "/child", "text": "child", "found_on": target}
    ]
    assert [page["url"] for page in result.pages] == [target]


async def test_scroll_checks_each_document_before_queuing_its_links(
    browser: Any, site: Site
) -> None:
    site.html(
        "/",
        """<a href="/first">first</a><div style="height: 300vh"></div>
        <script>onscroll = () => location.replace('/excluded')</script>""",
    )
    site.html(
        "/excluded",
        """<a href="/skip">skip</a><div style="height: 300vh"></div>
        <script>
        history.replaceState({}, '', '/visible');
        onscroll = () => location.replace('/last');
        </script>""",
    )
    site.html("/last", "<a href='/follow'>follow</a>")
    site.html("/first", "First")
    site.html("/follow", "Follow")

    result = await crawl_result(
        browser, site.internal, exclude_url_regex="/excluded", format="html"
    )

    assert requested_paths(site) == ["/", "/excluded", "/last", "/first", "/follow"]
    assert result.link_records() == [
        {"url": site.internal + "/first", "text": "first", "found_on": site.internal + "/"},
        {"url": site.internal + "/skip", "text": "skip", "found_on": site.internal + "/excluded"},
        {"url": site.internal + "/follow", "text": "follow", "found_on": site.internal + "/last"},
    ]
    assert result.pages[0]["url"] == site.internal + "/last"


async def test_external_links_are_collected_without_visiting(browser: Any, site: Site) -> None:
    site.html("/", f"<a href='{site.external}/page'>external</a><a href='/internal'>internal</a>")
    site.html("/internal", "<a href='/found'>found</a>")
    urls = await crawl(browser, site.internal, depth="1")
    assert urls == [
        site.external + "/page",
        site.internal + "/internal",
        site.internal + "/found",
    ]
    assert all(host != urlsplit(site.external).netloc for host, _ in site.requests)


async def test_external_and_internal_depths_are_independent(browser: Any, site: Site) -> None:
    site.html("/", f"<a href='{site.external}/external'>external</a>")
    site.html("/external", f"<a href='{site.internal}/return'>return</a>")
    site.html("/return", f"<a href='{site.external}/too-deep'>external again</a>")
    urls = await crawl(browser, site.internal, depth="1", external_depth="1")
    assert urls == [
        site.external + "/external",
        site.internal + "/return",
        site.external + "/too-deep",
    ]
    assert [path for _, path in site.requests if path != "/favicon.ico"] == [
        "/",
        "/external",
        "/return",
    ]


async def test_collected_url_can_become_visitable_via_another_route(
    browser: Any, site: Site
) -> None:
    site.html(
        "/", f"<a href='/internal'>internal</a><a href='{site.external}/external'>external</a>"
    )
    site.html("/internal", "<a href='/target'>target</a>")
    site.html("/external", f"<a href='{site.internal}/target'>target</a>")
    site.html("/target", "<a href='/found'>found</a>")
    urls = await crawl(browser, site.internal, depth="1", external_depth="1")
    assert urls == [
        site.internal + "/internal",
        site.external + "/external",
        site.internal + "/target",
        site.internal + "/target",
        site.internal + "/found",
    ]
    assert [path for _, path in site.requests if path != "/favicon.ico"] == [
        "/",
        "/internal",
        "/external",
        "/target",
    ]


async def test_repeated_links_queue_once_and_keep_the_first_visitable_route() -> None:
    url = "https://example.com/target"
    page = MagicMock()
    options = validate_options(
        CrawlCommand(url="https://example.com", depth="1", external_depth="1")
    )
    page.evaluate = AsyncMock(return_value=(options.url, "", [(url, "first"), (url, "second")]))
    crawler = _Crawler(cast(BrowserContext, MagicMock()), options, re.compile(r"^example\.com$"))
    visit = _PageVisit(crawler, cast(Page, page), Candidate(options.url, Depth(), None))

    await visit.collect_links(Depth(internal=1), options.url)
    visit.publish()
    assert crawler.progress.link_records() == [
        {"url": url, "text": "first", "found_on": options.url},
        {"url": url, "text": "second", "found_on": options.url},
    ]
    assert not crawler.pending

    for _ in range(21):
        await visit.collect_links(Depth(external=1), options.url)
    await visit.collect_links(Depth(), options.url)
    assert len(visit.discovered) == 2
    assert len(visit.candidates) == 3
    visit.publish()

    assert list(crawler.pending) == [
        Candidate(url, Depth(internal=1, external=1), Depth(external=1))
    ]


async def test_link_order_is_independent_of_first_visitable_route_order() -> None:
    options = validate_options(CrawlCommand(url="https://example.com", depth="1"))
    first = options.url + "a"
    second = options.url + "b"
    other_source = options.url + "other"
    page = MagicMock()
    page.evaluate = AsyncMock(
        side_effect=[
            (options.url, "", [(first, "A")]),
            (options.url, "", [(second, "B"), (first, " A ")]),
            (other_source, "", [(second, "B")]),
        ]
    )
    crawler = _Crawler(MagicMock(), options, re.compile(r"^example\.com$"))
    visit = _PageVisit(crawler, page, Candidate(options.url, Depth(), None))

    await visit.collect_links(Depth(internal=1), options.url)
    await visit.collect_links(Depth(), options.url)
    await visit.collect_links(Depth(), options.url)
    assert not crawler.progress.links
    assert not crawler.pending
    visit.publish()

    assert crawler.progress.link_records() == [
        {"url": first, "text": "A", "found_on": options.url},
        {"url": second, "text": "B", "found_on": options.url},
        {"url": second, "text": "B", "found_on": other_source},
    ]
    assert list(crawler.pending) == [
        Candidate(second, Depth(internal=1), Depth()),
        Candidate(first, Depth(internal=1), Depth()),
    ]


async def test_repeated_filtered_links_are_checked_once_per_visit() -> None:
    url = "https://example.com/article"
    options = validate_options(CrawlCommand(url="https://example.com", include_url_regex=r"\.pdf$"))
    crawler = _Crawler(MagicMock(), options, re.compile(r"^example\.com$"))
    sources = [options.url, options.url + "other"]
    with patch.object(crawler, "passes_url_filter", wraps=crawler.passes_url_filter) as matches:
        for source in sources:
            page = MagicMock()
            page.evaluate = AsyncMock(return_value=(source, "", [(url, "first"), (url, "second")]))
            visit = _PageVisit(crawler, page, Candidate(source, Depth(), None))
            await visit.collect_links(Depth(), source)
            await visit.collect_links(Depth(), source)
            visit.publish()

    assert matches.call_args_list == [call(url), call(url)]
    assert not crawler.pending
    assert crawler.progress.link_records() == [
        {"url": url, "text": text, "found_on": source}
        for source in sources
        for text in ("first", "second")
    ]


async def test_custom_host_regex_replaces_default_but_always_visits_start(
    browser: Any, site: Site
) -> None:
    site.html("/", f"<a href='{site.external}/inside'>inside</a><a href='/outside'>outside</a>")
    site.html("/inside", "<a href='/found'>found</a>")
    urls = await crawl(browser, site.internal, depth="1", internal_host_regex="local")
    assert urls == [site.external + "/inside", site.internal + "/outside", site.external + "/found"]
    assert all(path != "/outside" for _, path in site.requests)


@pytest.mark.parametrize("concurrency", ["1", "2"])
async def test_include_url_regex_visits_only_matching_links_and_collects_all(
    browser: Any, site: Site, concurrency: str
) -> None:
    site.html(
        "/",
        f"""<a href='/docs/a'>a</a><a href='/blog'>blog</a>
        <a href='{site.external}/docs/c'>external</a>""",
    )
    site.html("/docs/a", "<a href='/docs/deep'>deep</a>")
    site.html("/blog", "<a href='/blog/found'>found</a>")
    site.html("/docs/c", "external")

    result = await crawl_result(
        browser,
        site.internal,
        depth="1",
        external_depth="1",
        concurrency=concurrency,
        include_url_regex=r"/docs/",
    )

    assert sorted(page["url"] for page in result.pages) == [
        site.internal + "/",
        site.internal + "/docs/a",
        site.external + "/docs/c",
    ]
    assert [link["url"] for link in result.link_records()] == [
        site.internal + "/docs/a",
        site.internal + "/blog",
        site.external + "/docs/c",
        site.internal + "/docs/deep",
    ]
    assert all(path not in ("/blog", "/blog/found", "/docs/deep") for _, path in site.requests)


async def test_exclude_url_regex_skips_matching_links_but_collects_them(
    browser: Any, site: Site
) -> None:
    site.html("/", "<a href='/keep'>keep</a><a href='/skip'>skip</a>")
    site.html("/keep", "<a href='/skip'>skip again</a>")

    result = await crawl_result(browser, site.internal, depth="1", exclude_url_regex=r"/skip")

    assert [page["url"] for page in result.pages] == [
        site.internal + "/",
        site.internal + "/keep",
    ]
    assert [link["url"] for link in result.link_records()] == [
        site.internal + "/keep",
        site.internal + "/skip",
        site.internal + "/skip",
    ]
    assert all(path != "/skip" for _, path in site.requests)


async def test_exclude_url_regex_wins_when_both_filters_match(browser: Any, site: Site) -> None:
    site.html("/", "<a href='/both'>both</a><a href='/included'>included</a>")
    site.html("/included", "<a href='/found'>found</a>")

    result = await crawl_result(
        browser,
        site.internal,
        depth="2",
        include_url_regex=r"/",
        exclude_url_regex=r"/both",
    )

    assert [page["url"] for page in result.pages] == [
        site.internal + "/",
        site.internal + "/included",
        site.internal + "/found",
    ]
    assert [link["url"] for link in result.link_records()] == [
        site.internal + "/both",
        site.internal + "/included",
        site.internal + "/found",
    ]


async def test_url_filters_match_the_whole_resolved_url_with_query_and_fragment(
    browser: Any, site: Site
) -> None:
    site.html(
        "/",
        "<a href='?print=1'>print</a><a href='#section'>section</a><a href='/plain'>plain</a>",
    )

    result = await crawl_result(browser, site.internal, include_url_regex=r"\?print=1|#section$")

    assert [page["url"] for page in result.pages] == [
        site.internal + "/",
        site.internal + "/?print=1",
        site.internal + "/#section",
    ]


async def test_url_filters_do_not_apply_to_the_start_url(browser: Any, site: Site) -> None:
    site.html("/", "<a href='/found'>found</a>")

    result = await crawl_result(
        browser,
        site.internal,
        include_url_regex=r"/found",
        exclude_url_regex=re.escape(site.internal) + r"/$",
    )

    assert [page["url"] for page in result.pages] == [
        site.internal + "/",
        site.internal + "/found",
    ]


async def test_url_filters_apply_to_links_but_not_redirect_destinations(
    browser: Any, site: Site, capsys: Any
) -> None:
    site.html("/", "<a href='/alias'>alias</a>")
    site.redirect("/alias", "/middle")
    site.redirect("/middle", "/landing")
    site.html(
        "/landing",
        "<a href='/child'>child</a><a href='/child-blocked'>blocked</a><a href='/other'>other</a>",
    )

    result = await crawl_result(
        browser,
        site.internal,
        include_url_regex=r"/(alias|child)",
        exclude_url_regex=r"/(middle|landing|child-blocked)",
        format="html",
    )

    assert [page["url"] for page in result.pages] == [
        site.internal + "/",
        site.internal + "/landing",
        site.internal + "/child",
    ]
    assert [link["url"] for link in result.link_records()] == [
        site.internal + path for path in ("/alias", "/child", "/child-blocked", "/other")
    ]
    assert requested_paths(site) == ["/", "/alias", "/middle", "/landing", "/child"]
    assert capsys.readouterr().err == ""


async def test_robots_still_checks_links_kept_collect_only_by_the_url_filter(
    browser: Any, site: Site
) -> None:
    site.html("/robots.txt", "User-agent: *\nDisallow: /private")
    site.html(
        "/",
        f"<a href='{site.external}/private'>private</a><a href='{site.external}/public'>public</a>",
    )

    result = await crawl_result(
        browser,
        site.internal,
        respect_robots=True,
        external_depth="1",
        include_url_regex=re.escape(site.internal),
    )

    assert [page["url"] for page in result.pages] == [site.internal + "/"]
    assert result.link_records() == [
        {"url": site.external + "/public", "text": "public", "found_on": site.internal + "/"}
    ]
    assert [path for _, path in site.requests if path != "/favicon.ico"] == [
        "/robots.txt",
        "/",
        "/robots.txt",
    ]


async def test_http_failure_warns_and_other_pages_continue(
    browser: Any, site: Site, capsys: Any
) -> None:
    site.html("/", "<a href='/bad'>bad</a><a href='/good'>good</a>")
    site.pages["/bad"] = (404, {}, "not found")
    site.html(
        "/good",
        "<title>Article</title><p>Rendered text for the article.</p><a href='/found'>found</a>",
    )
    result = await crawl_result(browser, site.internal, depth="1")
    assert [link["url"] for link in result.link_records()] == [
        site.internal + p for p in ("/bad", "/good", "/found")
    ]
    first, second = result.pages
    assert first["url"] == site.internal + "/"
    assert second["url"] == site.internal + "/good"
    assert second["body"].startswith(f"# Article\n\n- URL: {second['url']}")
    assert "Rendered text for the article." in second["body"]
    assert result.as_json() == {"links": result.link_records(), "pages": [first, second]}
    assert "http 404" in capsys.readouterr().err


async def test_push_state_is_part_of_the_same_document(browser: Any, site: Site) -> None:
    site.html(
        "/",
        "<script>history.pushState({}, '', '/spa/');document.write('<a href=\"child\">child</a>')</script>",
    )
    result = await crawl_result(browser, site.internal, limit="1", format="md")
    assert result.link_records() == [
        {"url": site.internal + "/spa/child", "text": "child", "found_on": site.internal + "/"}
    ]
    assert result.pages[0]["url"] == site.internal + "/spa/"
    assert f"- URL: {site.internal}/spa/" in result.pages[0]["body"]
    assert all(path != "/spa/" for _, path in site.requests)


@pytest.mark.parametrize("format", ["links", "html"])
async def test_repeated_same_document_changes_during_content_reads_keep_the_visit(
    browser: Any, site: Site, monkeypatch: pytest.MonkeyPatch, format: str
) -> None:
    site.html("/", "<a href='/child'>child</a><div style='height:200vh'></div>")
    content = Page.content
    last_revision = 0

    async def change_url_during_read(page: Page) -> str:
        nonlocal last_revision
        last_revision = await page.evaluate(
            """duringLoad => {
                if (!duringLoad && !window.scrollY) return 0;
                const revision = (Number(history.state) || 0) + 1;
                history.replaceState(revision, '', `/view-${revision}#current`);
                document.title = `Revision ${revision}`;
                return revision;
            }""",
            format == "html",
        )
        return await content(page)

    monkeypatch.setattr(Page, "content", change_url_during_read)
    result = await crawl_result(browser, site.internal, limit="1", format=format)

    assert requested_paths(site) == ["/"]
    assert result.link_records() == [
        {"url": site.internal + "/child", "text": "child", "found_on": site.internal + "/"}
    ]
    assert last_revision > 0
    if format == "html":
        (article,) = result.pages
        assert f"<title>Revision {last_revision}</title>" in article["body"]
        assert article["url"] == f"{site.internal}/view-{last_revision}#current"


@pytest.mark.parametrize("destination", ["/new", "about:blank"])
async def test_new_document_during_final_read_replaces_the_stale_html(
    browser: Any, site: Site, monkeypatch: pytest.MonkeyPatch, destination: str
) -> None:
    site.html("/", "<div style='height:200vh'>Old content</div>")
    site.html("/new", "<p>New content</p>")
    target = site.internal + destination if destination == "/new" else destination
    content = Page.content
    expected_html = ""

    async def navigate_during_read(page: Page) -> str:
        nonlocal expected_html
        html = await content(page)
        if await page.evaluate("window.scrollY > 0"):
            await page.goto(target)
            expected_html = await content(page)
        return html

    monkeypatch.setattr(Page, "content", navigate_during_read)
    result = await crawl_result(browser, site.internal, limit="1", format="html")

    assert requested_paths(site) == (["/", "/new"] if destination == "/new" else ["/"])
    assert expected_html and "Old content" not in expected_html
    if destination == "/new":
        assert "New content" in expected_html
    assert result.pages == [{"url": target, "body": expected_html}]


async def test_final_challenge_is_checked_despite_same_document_url_changes(
    browser: Any, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.html("/", "<div style='height:200vh'></div>")
    content = Page.content

    async def challenge_during_final_read(page: Page) -> str:
        await page.evaluate("""() => {
            if (!window.scrollY) return;
            location.hash += 'x';
            document.title = 'Just a moment...';
        }""")
        return await content(page)

    monkeypatch.setattr(Page, "content", challenge_during_final_read)
    with pytest.raises(CrawlError, match="captcha"):
        await crawl(browser, site.internal, limit="1")
    assert requested_paths(site) == ["/", "/"]


async def test_same_document_hash_and_distinct_hash_routes(browser: Any, site: Site) -> None:
    site.html(
        "/",
        """<script>
        if (!location.hash) location.hash = 'start';
        document.write('<a href="#next">next</a><a href="/found-' + location.hash.slice(1) + '">found</a>');
        </script>""",
    )
    urls = await crawl(browser, site.internal, depth="1", limit="2")
    assert urls == [site.internal + p for p in ("/#next", "/found-start", "/#next", "/found-next")]
    assert [path for _, path in site.requests if path != "/favicon.ico"] == ["/", "/"]


@pytest.mark.parametrize(
    "args",
    [
        ["fetch", "https://example.com", "--json"],
        ["crawl", "https://example.com", "--json"],
        ["fetch", "https://example.com", "--format", "links"],
        ["crawl", "https://example.com", "--format", "invalid"],
        ["crawl", "https://example.com", "--output-dir", ""],
        ["crawl", "https://example.com", "--format", "links", "--output-dir", "pages"],
        ["crawl", "ftp://example.com"],
        ["crawl", "http://%zz/"],
        ["crawl", "http://127.0.0.999/"],
        ["crawl", "http://example.com", "--depth", "-1"],
        ["crawl", "http://example.com", "--depth", "0"],
        ["crawl", "http://example.com", "--limit", "0"],
        ["crawl", "http://example.com", "--external-depth", "0"],
        ["crawl", "http://example.com", "--concurrency", "0"],
        ["crawl", "http://example.com", "--concurrency", "5"],
        ["crawl", "http://example.com", "--concurrency", "1.5"],
        ["crawl", "http://example.com", "--interval", "-1"],
        ["crawl", "http://example.com", "--interval", "abc"],
        ["crawl", "http://example.com", "--interval", "nan"],
        ["crawl", "http://example.com", "--interval", "1e400"],
        ["crawl", "http://example.com", "--timeout", "0"],
        ["crawl", "http://example.com", "--timeout", "-1"],
        ["crawl", "http://example.com", "--timeout", "1.5"],
        ["crawl", "http://example.com", "--timeout", "abc"],
        ["crawl", "http://example.com", "--internal-host-regex", "["],
        ["crawl", "http://example.com", "--internal-host-regex", "a{4294967296}"],
        ["crawl", "http://example.com", "--internal-host-regex", "(" * 500],
        ["crawl", "http://example.com", "--include-url-regex", "["],
        ["crawl", "http://example.com", "--include-url-regex", "a{4294967296}"],
        ["crawl", "http://example.com", "--exclude-url-regex", "["],
        ["crawl", "http://example.com", "--exclude-url-regex", "(" * 500],
    ],
)
def test_invalid_input_fails_before_session_start(
    monkeypatch: pytest.MonkeyPatch, capsys: Any, args: list[str]
) -> None:
    def unexpected_start() -> None:
        raise AssertionError("browser started")

    monkeypatch.setattr("monomi.browser.session.SharedBrowserSession", unexpected_start)
    assert cli.main(args) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert len(captured.err.splitlines()) == 1
    for flag, reason in (
        ("--internal-host-regex", "Invalid internal host regex"),
        ("--include-url-regex", "Invalid include URL regex"),
        ("--exclude-url-regex", "Invalid exclude URL regex"),
        ("--timeout", "Invalid --timeout"),
    ):
        if flag in args:
            assert reason in captured.err


@pytest.mark.parametrize(
    ("flag", "reason"),
    [
        ("--internal-host-regex", "Invalid internal host regex"),
        ("--include-url-regex", "Invalid include URL regex"),
        ("--exclude-url-regex", "Invalid exclude URL regex"),
    ],
)
def test_cli_reports_invalid_nested_set_on_one_line(flag: str, reason: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "monomi", "crawl", "https://example.com/", flag, "[["],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    assert reason in result.stderr


def test_cli_outputs_json_and_closes_session(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    closed = []

    class Session:
        async def close(self) -> list[str]:
            closed.append(True)
            return []

    async def fake_crawl(
        session: Any, options: Any, *, deadline: float | None, progress: CrawlProgress
    ) -> CrawlProgress:
        assert deadline is None
        if options.format != "links":
            progress.pages.append({"url": options.url, "body": f"- URL: {options.url}"})
        return progress

    monkeypatch.setattr("monomi.browser.session.SharedBrowserSession", Session)
    monkeypatch.setattr("monomi.crawl.execute_crawl", fake_crawl)
    url = "https://example.com/"
    assert cli.main(["crawl", url]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "links": [],
        "pages": [{"url": url, "body": f"- URL: {url}"}],
    }
    assert cli.main(["crawl", url, "--format", "links"]) == 0
    assert json.loads(capsys.readouterr().out) == {"links": []}
    assert closed == [True, True]


async def test_cli_timeout_waiting_for_a_slot_returns_empty_links(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: Any
) -> None:
    monkeypatch.setattr(
        "monomi.serve.commands.get_serve_state_path", lambda port: tmp_path / "serve.json"
    )
    connect = AsyncMock()
    monkeypatch.setattr(SharedBrowserSession, "_connect", connect)
    command = CrawlCommand(url="https://example.com/", format="links", timeout="1")
    async with (
        asyncio.timeout(5),
        serve.browser_slot(),
        serve.browser_slot(),
        serve.browser_slot(),
        serve.browser_slot(),
    ):
        assert await cli._run_crawl(command) == 0

    connect.assert_not_awaited()
    output = capsys.readouterr()
    assert output.err == ""
    assert json.loads(output.out) == {"links": [], "timedOut": True}


@pytest.mark.parametrize("expires_during", ["read", "close"])
def test_cli_timeout_keeps_only_pages_read_before_the_deadline(
    monkeypatch: pytest.MonkeyPatch, capsys: Any, expires_during: str
) -> None:
    url = "https://example.com/"
    now = 0.0
    monkeypatch.setattr("monomi.signals._monotonic_clock", lambda: now)

    async def read(visit: _PageVisit) -> tuple[str, str]:
        nonlocal now
        if expires_during == "read":
            now = 60.0
        return visit.candidate.url, "body"

    async def close() -> None:
        nonlocal now
        now = 60.0

    browser = AsyncMock()
    page = MagicMock(evaluate=AsyncMock(return_value=url), close=close)
    browser.new_context.return_value.new_page.return_value = page
    monkeypatch.setattr(
        "monomi.browser.session.SharedBrowserSession", lambda: LocalSession(browser)
    )
    monkeypatch.setattr(_PageVisit, "read", read)

    assert cli.main(["crawl", url, "--timeout", "60"]) == 0
    pages = [{"url": url, "body": "body"}] if expires_during == "close" else []
    assert json.loads(capsys.readouterr().out) == {"links": [], "pages": pages, "timedOut": True}


async def test_timeout_during_parallel_visit_cleanup_preserves_completed_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://example.com/"
    options = validate_options(CrawlCommand(url=url, concurrency="2"))
    crawler = _Crawler(MagicMock(), options, re.compile(r"^example\.com$"), deadline=60.0)
    now = 0.0
    monkeypatch.setattr("monomi.signals._monotonic_clock", lambda: now)
    pending_started = asyncio.Event()
    pending_closed = asyncio.Event()
    timeout = asyncio.timeout(None)

    async def close_completed() -> None:
        nonlocal now
        await pending_started.wait()
        now = 60.0

    async def close_pending() -> None:
        timeout.reschedule(asyncio.get_running_loop().time())
        await asyncio.sleep(0)
        pending_closed.set()

    completed = _PageVisit(
        crawler, MagicMock(close=close_completed), Candidate(url, Depth(1), Depth())
    )
    pending = _PageVisit(
        crawler, MagicMock(close=close_pending), Candidate(url + "pending", Depth(1), Depth())
    )

    async def read(visit: _PageVisit) -> tuple[str, str]:
        if visit is pending:
            pending_started.set()
            await asyncio.Event().wait()
        return visit.candidate.url, "body"

    monkeypatch.setattr(_PageVisit, "read", read)
    with pytest.raises(TimeoutError):
        async with timeout:
            await crawler.run_wave([completed, pending], None)

    assert crawler.progress.pages == [{"url": url, "body": "body"}]
    assert pending_closed.is_set()
    assert not crawler.visits


@pytest.mark.parametrize("save", [False, True])
async def test_cli_timeout_during_robots_check_keeps_allowed_links_and_completed_pages(
    browser: Any,
    site: Site,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: Any,
    save: bool,
) -> None:
    site.html("/robots.txt", "User-agent: *\nDisallow: /private")
    site.html("/", "<a href='/next'>next</a>")
    site.html(
        "/next", "<a href='/private'>private</a><a href='/ok'>ok</a><a href='/pending'>pending</a>"
    )
    monkeypatch.setattr(
        "monomi.browser.session.SharedBrowserSession", lambda: LocalSession(browser)
    )
    now = 0.0
    monkeypatch.setattr("monomi.signals._monotonic_clock", lambda: now)
    allows = Robots.allows

    async def check_link(robots: Robots, url: str) -> bool:
        nonlocal now
        if url == site.internal + "/pending":
            now = 60.0
        return await allows(robots, url)

    monkeypatch.setattr(Robots, "allows", check_link)
    command = CrawlCommand(
        url=site.internal,
        respect_robots=True,
        format="html",
        timeout="60",
        output_dir=str(tmp_path) if save else None,
    )
    assert await cli._run_crawl(command) == 0
    output = capsys.readouterr()
    assert output.err == ""
    root = site.internal + "/"
    next_url = site.internal + "/next"
    result = json.loads(output.out)
    (page,) = result.pop("pages")
    assert result == {
        "links": [
            {"url": next_url, "text": "next", "found_on": root},
            {"url": site.internal + "/ok", "text": "ok", "found_on": next_url},
        ],
        "timedOut": True,
    }
    assert page["url"] == root
    body = Path(page["path"]).read_text(encoding="utf-8") if save else page["body"]
    assert 'href="/next"' in body
    assert not browser.contexts


async def test_save_markdown_without_body_or_overwrite(
    browser: Any, site: Site, tmp_path: Path
) -> None:
    site.html("/", "<title>Empty article</title>")
    directory = tmp_path / "nested" / "pages"
    url = site.internal + "/"
    first = await crawl_result(browser, url, output_dir=str(directory))
    (page,) = first.pages
    path = Path(page["path"])
    assert path.parent == directory and path.suffix == ".md"
    assert page == {"url": url, "path": str(path)}
    assert path.read_bytes() == f"# Empty article\n\n- URL: {url}".encode()
    assert first.as_json() == {"links": [], "pages": [page]}
    site.html("/", "<title>Another article</title>")
    second = await crawl_result(browser, url, output_dir=str(directory))
    assert second.pages[0]["path"] != str(path)
    assert path.read_bytes() == f"# Empty article\n\n- URL: {url}".encode()


def test_cli_reports_save_error_before_browser_start(tmp_path: Path, capsys: Any) -> None:
    path = tmp_path / "file"
    path.write_text("keep", encoding="utf-8")
    assert cli.main(["crawl", "https://example.com", "--output-dir", str(path)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert str(path) in captured.err and len(captured.err.splitlines()) == 1
    assert path.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize(
    ("signum", "exit_code"),
    [(signal.SIGINT, 130), (signal.SIGTERM, 143)]
    + ([(signal.SIGHUP, 129)] if hasattr(signal, "SIGHUP") else []),
)
@pytest.mark.parametrize("timeout_args", [[], ["--timeout", "60"]])
def test_signal_closes_shared_session(
    monkeypatch: pytest.MonkeyPatch,
    signum: int,
    exit_code: int,
    timeout_args: list[str],
    capsys: Any,
) -> None:
    closed = []

    class Session:
        async def close(self) -> list[str]:
            closed.append(True)
            return []

    async def interrupted_crawl(session: Any, options: Any, **kwargs: Any) -> CrawlProgress:
        signal.raise_signal(signum)
        await asyncio.Event().wait()
        return CrawlProgress()

    monkeypatch.setattr("monomi.browser.session.SharedBrowserSession", Session)
    monkeypatch.setattr("monomi.crawl.execute_crawl", interrupted_crawl)
    assert cli.main(["crawl", "https://example.com", *timeout_args]) == exit_code
    assert capsys.readouterr().out == ""
    assert closed == [True]


@pytest.mark.parametrize("timeout", [None, "60"])
async def test_cli_json_preserves_rendered_link_text_and_visited_sources(
    browser: Any, site: Site, monkeypatch: pytest.MonkeyPatch, capsys: Any, timeout: str | None
) -> None:
    site.html("/robots.txt", "User-agent: *\nDisallow: /hidden")
    site.redirect("/", "/index")
    site.html(
        "/index",
        """
        <a href="/alias">  Current <b>rate</b>
           sheet </a><a href="/alias">Current rate sheet</a>
        <a href="/alias"><img alt="not text"></a>
        <a href="/hidden">private</a>
        <script>history.pushState({}, '', '/spa/');
        document.body.insertAdjacentHTML('beforeend', '<a href="file">JS</a>');</script>
    """,
    )
    site.redirect("/alias", "/final")
    site.html("/final", '<a href="/alias">Current rate sheet</a><a href="/">start</a>')
    monkeypatch.setattr(
        "monomi.browser.session.SharedBrowserSession", lambda: LocalSession(browser)
    )
    command = CrawlCommand(url=site.internal, respect_robots=True, limit="2", timeout=timeout)
    assert await cli._run_crawl(command) == 0
    root, index, alias, file, final = [
        site.internal + path for path in ("/", "/index", "/alias", "/spa/file", "/final")
    ]
    result = json.loads(capsys.readouterr().out)
    pages = result.pop("pages")
    assert [page["url"] for page in pages] == [site.internal + "/spa/", final]
    assert all(f"- URL: {page['url']}" in page["body"] for page in pages)
    assert result == {
        "links": [
            {"url": alias, "text": "Current rate sheet", "found_on": index},
            {"url": alias, "text": "", "found_on": index},
            {"url": file, "text": "JS", "found_on": index},
            {"url": alias, "text": "Current rate sheet", "found_on": final},
            {"url": root, "text": "start", "found_on": final},
        ],
    }
    assert [path for _, path in site.requests if path != "/favicon.ico"] == [
        "/robots.txt",
        "/",
        "/index",
        "/alias",
        "/final",
    ]


async def test_start_redirect_keeps_the_start_depth_and_bypasses_filters(
    browser: Any, site: Site
) -> None:
    site.redirect("/", site.external + "/landing")
    site.html("/landing", "<a href='/child'>child</a>")

    result = await crawl_result(
        browser,
        site.internal,
        external_depth="1",
        include_url_regex="/child",
        exclude_url_regex="/landing",
        format="html",
    )

    assert [page["url"] for page in result.pages] == [
        site.external + "/landing",
        site.external + "/child",
    ]
    assert requested_paths(site) == ["/", "/landing", "/child"]


def requested_paths(site: Site) -> list[str]:
    return [path for _, path in site.requests if path != "/favicon.ico"]


async def test_concurrency_visits_a_wave_at_once_and_waits_for_it_to_finish(
    browser: Any, site: Site
) -> None:
    site.html("/", """<a href='/a'>a</a><a href='/b'>b</a><a href='/c'>c</a><a href='/d'>d</a>""")
    for path in ("/a", "/b", "/c", "/d"):
        site.html(path, f"<title>{path}</title>")
        site.delays[path] = 0.3

    result = await crawl_result(browser, site.internal, concurrency="2", depth="1")

    assert [page["url"] for page in result.pages] == [
        site.internal + path for path in ("/", "/a", "/b", "/c", "/d")
    ]
    paths = requested_paths(site)
    assert paths[0] == "/" and set(paths[1:3]) == {"/a", "/b"} and set(paths[3:5]) == {"/c", "/d"}
    assert site.started["/b"] - site.started["/a"] < 0.3
    assert site.started["/c"] - site.started["/a"] >= 0.3


async def test_concurrency_never_exceeds_the_remaining_limit(browser: Any, site: Site) -> None:
    site.html("/", "<a href='/a'>a</a><a href='/b'>b</a><a href='/c'>c</a>")

    result = await crawl_result(browser, site.internal, concurrency="4", limit="3", depth="1")

    assert [page["url"] for page in result.pages] == [
        site.internal + path for path in ("/", "/a", "/b")
    ]
    assert set(requested_paths(site)) == {"/", "/a", "/b"}


async def test_parallel_visit_failure_warns_and_the_others_continue(
    browser: Any, site: Site, capsys: Any
) -> None:
    site.html("/", "<a href='/bad'>bad</a><a href='/good'>good</a>")
    site.pages["/bad"] = (404, {}, "not found")
    site.html("/good", "<title>Good</title>")

    result = await crawl_result(browser, site.internal, concurrency="2", depth="1")

    assert [page["url"] for page in result.pages] == [site.internal + "/", site.internal + "/good"]
    assert "http 404" in capsys.readouterr().err


async def test_parallel_redirect_to_a_wave_sibling_reads_it_once(browser: Any, site: Site) -> None:
    site.html("/", "<a href='/alias'>alias</a><a href='/final'>final</a>")
    site.redirect("/alias", "/final")
    site.html("/final", "<title>Final</title>")

    result = await crawl_result(browser, site.internal, concurrency="2", depth="1")

    assert [page["url"] for page in result.pages] == [site.internal + "/", site.internal + "/final"]
    assert sorted(requested_paths(site)) == ["/", "/alias", "/final", "/final"]


async def test_only_the_owner_retries_a_shared_redirect_target(
    browser: Any, site: Site, capsys: Any
) -> None:
    site.html("/", "<a href='/a'>a</a><a href='/b'>b</a>")
    site.redirect("/a", "/final")
    site.redirect("/b", "/final")
    site.html("/final", "<title>Just a moment...</title>")

    result = await crawl_result(browser, site.internal, concurrency="2", limit="3")

    paths = requested_paths(site)
    assert sorted([paths.count("/a"), paths.count("/b")]) == [1, 2]
    assert paths.count("/final") == 3
    assert [page["url"] for page in result.pages] == [site.internal + "/"]
    assert capsys.readouterr().err.count("captcha") == 1


async def test_parallel_visits_publish_links_in_completion_order_and_use_that_depth(
    browser: Any, site: Site
) -> None:
    site.html("/", f"""<a href='/slow'>slow</a><a href='{site.external}/fast'>fast</a>""")
    site.html("/slow", "<a href='/shared'>shared</a>")
    site.delays["/slow"] = 1.0
    site.html("/fast", f"<a href='{site.internal}/shared'>shared</a>")
    start = site.internal + "/"
    slow = site.internal + "/slow"
    fast = site.external + "/fast"
    shared = site.internal + "/shared"

    result = await crawl_result(
        browser, site.internal, concurrency="2", depth="1", external_depth="1", format="links"
    )

    assert result.link_records() == [
        {"url": slow, "text": "slow", "found_on": start},
        {"url": fast, "text": "fast", "found_on": start},
        {"url": shared, "text": "shared", "found_on": fast},
        {"url": shared, "text": "shared", "found_on": slow},
    ]
    assert "/shared" in requested_paths(site)


async def test_parallel_visits_save_pages_in_visit_order(
    browser: Any, site: Site, tmp_path: Path
) -> None:
    site.html("/", "<a href='/slow'>slow</a><a href='/fast'>fast</a>")
    site.html("/slow", "<title>Slow</title>")
    site.delays["/slow"] = 0.4
    site.html("/fast", "<title>Fast</title>")
    directory = tmp_path / "pages"

    result = await crawl_result(
        browser, site.internal, concurrency="2", depth="1", output_dir=str(directory)
    )

    assert [page["url"] for page in result.pages] == [
        site.internal + path for path in ("/", "/slow", "/fast")
    ]
    assert [Path(page["path"]).name for page in result.pages] == ["0001.md", "0002.md", "0003.md"]
    assert "# Fast" in (directory / "0003.md").read_text(encoding="utf-8")


async def test_interval_spaces_page_requests_of_one_origin(browser: Any, site: Site) -> None:
    site.html("/", "<a href='/a'>a</a><a href='/b'>b</a>")
    site.html("/a", "a")
    site.html("/b", "b")

    await crawl(browser, site.internal, concurrency="2", depth="1", interval="0.2")

    assert set(requested_paths(site)) == {"/", "/a", "/b"}
    starts = sorted(site.started[path] for path in ("/", "/a", "/b"))
    assert starts[1] - starts[0] >= 0.2
    assert starts[2] - starts[1] >= 0.2


@pytest.fixture
def worker_opens(site: Site, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    site.html(
        "/",
        """<body><script type="module">
        await navigator.serviceWorker.register('/worker.js');
        const registration = await navigator.serviceWorker.ready;
        if (registration.active) {
            document.body.innerHTML = "<a href='/a'>a</a><a href='/b'>b</a>";
        }
        </script>""",
    )
    starts: list[float] = []
    goto = Page.goto

    async def record_open(page: Page, url: str, **kwargs: Any) -> Any:
        starts.append(time.monotonic())
        return await goto(page, url, **kwargs)

    monkeypatch.setattr(Page, "goto", record_open)
    return starts


@pytest.fixture
def forwarding_worker(site: Site) -> None:
    site.pages["/worker.js"] = (
        200,
        {"Content-Type": "text/javascript"},
        "self.addEventListener('fetch', event => event.respondWith(fetch(event.request)));",
    )


@pytest.mark.parametrize("with_worker", [False, True])
async def test_document_open_preserves_the_direct_url_before_a_redirect(
    browser: Any, site: Site, forwarding_worker: None, with_worker: bool
) -> None:
    register = ""
    if with_worker:
        register = """await navigator.serviceWorker.register('/worker.js');
                      await navigator.serviceWorker.ready;"""
    site.html(
        "/",
        f"""<script>onload = async () => {{
            {register}
            document.open();
            document.write('<title>Rewritten</title>');
            document.close();
            location.replace('/alias#A');
        }}</script>""",
    )
    site.redirect("/alias", "/landing#B")
    site.html("/landing", "<a href='/alias#A'>alias</a><a href='/next'>next</a>")

    result = await crawl_result(browser, site.internal, limit="2", format="html")

    assert [page["url"] for page in result.pages] == [
        site.internal + "/landing#B",
        site.internal + "/next",
    ]
    assert [path for path in requested_paths(site) if path != "/worker.js"] == [
        "/",
        "/alias",
        "/landing",
        "/next",
    ]


def test_worker_self_redirect_is_skipped_when_pagehide_precedes_the_response() -> None:
    options = validate_options(CrawlCommand(url="https://example.com/"))
    crawler = _Crawler(MagicMock(), options, re.compile(r"^example\.com$"))
    page = MagicMock()
    visit = _PageVisit(crawler, page, Candidate(options.url, Depth(), None))
    alias = options.url + "alias"
    initial = MagicMock(url=options.url, frame=page.main_frame, redirected_from=None)
    initial.is_navigation_request.return_value = True
    landing = MagicMock(url=alias, frame=page.main_frame, redirected_from=None)
    landing.is_navigation_request.return_value = True
    landing.timing = {"requestStart": 0, "responseStart": 5}
    response = MagicMock(request=landing, frame=page.main_frame, status=200)

    def notify(payload: str) -> None:
        visit.record_navigation(
            MagicMock(
                page=page, worker=None, type="debug", text=crawler.navigation_prefix + payload
            )
        )

    visit.record_request(initial)
    visit.record_response(MagicMock(request=initial, frame=page.main_frame, status=200))
    visit.record_request(landing)
    notify(alias)
    visit.record_response(response)
    notify("redirect")

    with pytest.raises(_AlreadyVisited):
        visit.check_response(response, alias)


@pytest.mark.parametrize("automatic", [False, True])
async def test_worker_redirect_to_the_same_url_skips_the_landing(
    browser: Any, site: Site, worker_opens: list[float], forwarding_worker: None, automatic: bool
) -> None:
    path = "/alias" if automatic else "/a"
    if automatic:
        site.html("/a", "<script>location.replace('/alias')</script>")

    def redirect_once(headers: Message) -> SiteResponse:
        if headers.get("Cookie") != "seen=yes":
            return 302, {"Location": path, "Set-Cookie": "seen=yes; Path=/"}, ""
        return 200, {"Content-Type": "text/html"}, "<a href='/next'>next</a>"

    site.pages[path] = redirect_once
    result = await crawl_result(browser, site.internal, limit="2", format="html")

    assert requested_paths(site).count(path) == 2
    assert [page["url"] for page in result.pages] == [site.internal + "/"]
    assert [link["url"] for link in result.link_records()] == [
        site.internal + "/a",
        site.internal + "/b",
    ]


@pytest.mark.parametrize("automatic", [False, True])
async def test_worker_redirect_skips_an_already_visited_landing(
    browser: Any, site: Site, worker_opens: list[float], forwarding_worker: None, automatic: bool
) -> None:
    site.html("/a", "<title>Landing</title>")
    alias = "/alias" if automatic else "/b"
    if automatic:
        site.html("/b", "<script>location.replace('/alias')</script>")
    site.redirect(alias, "/a")

    result = await crawl_result(browser, site.internal, format="html")

    assert [page["url"] for page in result.pages] == [site.internal + "/", site.internal + "/a"]
    assert requested_paths(site).count("/a") == 2
    assert requested_paths(site).count(alias) == 1


@pytest.mark.parametrize(
    ("exclude", "external_depth", "follow"), [("/alias#A$", "2", False), ("/landing#B$", "1", True)]
)
async def test_worker_redirect_uses_the_direct_url_for_filter_and_depth(
    browser: Any,
    site: Site,
    forwarding_worker: None,
    exclude: str,
    external_depth: str,
    follow: bool,
) -> None:
    site.html(
        "/",
        """<script type="module">
        await navigator.serviceWorker.register('/worker.js');
        await navigator.serviceWorker.ready;
        Object.defineProperty(NavigationDestination.prototype, 'url', {
            get: () => location.origin + '/fake'
        });
        location.href = '/alias#A';
        document[Symbol.for('monomi.destination')] = location.origin + '/fake';
        console.debug(location.origin + '/fake');
        </script>""",
    )
    site.redirect("/alias", site.external + "/landing#B")
    site.html("/landing", "<a href='/child'>child</a>")

    result = await crawl_result(
        browser,
        site.internal,
        external_depth=external_depth,
        exclude_url_regex=exclude,
        format="html",
    )

    landing = site.external + "/landing#B"
    child = site.external + "/child"
    assert result.link_records() == [{"url": child, "text": "child", "found_on": landing}]
    assert [page["url"] for page in result.pages] == ([landing, child] if follow else [landing])
    assert requested_paths(site).count("/child") == int(follow)


@pytest.mark.parametrize("respect_robots", [False, True])
async def test_service_worker_opens_are_spaced_without_waiting_for_the_first_response(
    browser: Any, site: Site, respect_robots: bool, worker_opens: list[float]
) -> None:
    site.html("/robots.txt", "User-agent: *\nCrawl-delay: 0.4")
    site.pages["/worker.js"] = (
        200,
        {"Content-Type": "text/javascript"},
        """const secondVisit = Promise.withResolvers();
        let visits = 0;
        self.addEventListener('fetch', event => {
            if (event.request.mode !== 'navigate') return;
            const response = fetch(event.request.url + '?worker');
            if (++visits === 2) secondVisit.resolve();
            event.respondWith(secondVisit.promise.then(() => response));
        });""",
    )
    site.html("/a?worker", "a")
    site.html("/b?worker", "b")

    result = await crawl_result(
        browser,
        site.internal,
        depth="1",
        concurrency="2",
        format="html",
        respect_robots=respect_robots,
        interval="0.1" if respect_robots else "0.4",
    )

    urls = [link["url"] for link in result.link_records()]
    assert urls == [site.internal + "/a", site.internal + "/b"]
    assert {"/a?worker", "/b?worker"} <= site.started.keys()
    assert len(result.pages) == 3
    assert worker_opens[2] - worker_opens[1] >= 0.4


async def test_worker_open_timeout_does_not_shorten_the_interval(
    browser: Any,
    site: Site,
    worker_opens: list[float],
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    monkeypatch.setattr("monomi.crawl._OPEN_TIMEOUT_SEC", 1.5)
    site.pages["/worker.js"] = (
        200,
        {"Content-Type": "text/javascript"},
        """self.addEventListener('fetch', event => {
            if (new URL(event.request.url).pathname === '/a') {
                event.respondWith(new Promise(() => {}));
            }
        });""",
    )
    site.html("/b", "b")

    result = await crawl_result(browser, site.internal, depth="1", concurrency="2", interval="2")

    assert "timeout" in capsys.readouterr().err
    assert [page["url"] for page in result.pages] == [site.internal + "/", site.internal + "/b"]
    assert len(worker_opens) == 4
    assert worker_opens[2] - worker_opens[1] >= 2
    assert worker_opens[3] - worker_opens[2] >= 2


async def test_worker_fallback_route_wait_is_excluded_from_the_open_timeout(
    browser: Any, site: Site, worker_opens: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("monomi.crawl._OPEN_TIMEOUT_SEC", 2.5)
    site.pages["/worker.js"] = (
        200,
        {"Content-Type": "text/javascript"},
        """const secondPage = Promise.withResolvers();
        self.onmessage = () => secondPage.resolve();
        self.addEventListener('fetch', event => {
            if (new URL(event.request.url).pathname === '/a') {
                event.respondWith(secondPage.promise.then(() => Response.error()));
            }
        });""",
    )
    site.html("/a", "a")
    site.html(
        "/b",
        "<script>navigator.serviceWorker.ready.then(r => r.active.postMessage('release'))</script>",
    )

    result = await crawl_result(browser, site.internal, depth="1", concurrency="2", interval="1.6")

    assert len(result.pages) == 3
    assert len(worker_opens) == 3
    assert worker_opens[2] - worker_opens[1] >= 1.6
    assert site.started["/a"] - site.started["/b"] >= 1.6


@pytest.mark.parametrize(("crawl_delay", "interval"), [("0.3", "0.1"), ("0.1", "0.3")])
async def test_interval_and_crawl_delay_use_the_larger_gap(
    browser: Any, site: Site, crawl_delay: str, interval: str
) -> None:
    site.html("/robots.txt", f"User-agent: *\nCrawl-delay: {crawl_delay}")
    site.html("/", "<a href='/a'>a</a>")
    site.html("/a", "a")

    await crawl(
        browser, site.internal, respect_robots=True, interval=interval, depth="1", limit="2"
    )

    assert site.started["/a"] - site.started["/"] >= 0.3
