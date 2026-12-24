from __future__ import annotations

import asyncio
import math
import re
import subprocess
import sys
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import anyio
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from stealthweb.browser.session import close_context_safely
from stealthweb.crawl_output import CrawlError, CrawlProgress, PageDirectory, prepare_page_directory
from stealthweb.detect import is_fetch_challenge
from stealthweb.fetch.format import format_camoufox_markdown
from stealthweb.robots import Robots
from stealthweb.serve.playwright_node import resolve_node_executable
from stealthweb.signals import DeadlineExceededError, check_deadline

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext, Frame, Page, Route

    from stealthweb.args import CrawlCommand
    from stealthweb.browser.session import SharedBrowserSession


SCROLL_STEP_WAIT_SEC = 0.5
SCROLL_NETWORKIDLE_WAIT_SEC = 2.0
SCROLL_MAX_WAIT_SEC = 5.0
SCROLL_HEIGHT_POLL_SEC = 0.05
MAX_CONCURRENCY = 4
_NUMBER_PATTERN = r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"


@dataclass(frozen=True)
class CrawlOptions:
    url: str
    depth: int
    external_depth: int | None
    host_pattern: re.Pattern[str] | None
    limit: int
    respect_robots: bool = False
    concurrency: int = 1
    interval_sec: float = 0.0
    format: str = "markdown"
    output_dir: str | None = None
    include_url_pattern: re.Pattern[str] | None = None
    exclude_url_pattern: re.Pattern[str] | None = None


@dataclass(frozen=True)
class Depth:
    internal: int = 0
    external: int = 0


@dataclass(frozen=True)
class Candidate:
    url: str
    depth: Depth
    parent_depth: Depth | None


def validate_options(command: CrawlCommand) -> CrawlOptions:
    if command.output_dir == "":
        raise CrawlError("Invalid --output-dir: expected a directory")
    if command.output_dir is not None and command.format == "links":
        raise CrawlError("Cannot use --output-dir with --format links")
    url = _validate_url(command.url)

    return CrawlOptions(
        url=url,
        depth=_parse_number(command.depth, "--depth", 1, 2),
        external_depth=(
            _parse_number(command.external_depth, "--external-depth", 1, 0)
            if command.external_depth is not None
            else None
        ),
        host_pattern=_compile_option_pattern(command.internal_host_regex, "internal host regex"),
        limit=_parse_number(command.limit, "--limit", 1, 100),
        respect_robots=command.respect_robots,
        concurrency=_parse_number(
            command.concurrency, "--concurrency", 1, 1, maximum=MAX_CONCURRENCY
        ),
        interval_sec=_parse_seconds(command.interval, "--interval"),
        format=command.format,
        output_dir=command.output_dir,
        include_url_pattern=_compile_option_pattern(command.include_url_regex, "include URL regex"),
        exclude_url_pattern=_compile_option_pattern(command.exclude_url_regex, "exclude URL regex"),
    )


def _validate_url(raw: str) -> str:
    script = (
        "try { const u = new URL(require('fs').readFileSync(0, 'utf8')); "
        "if (!['http:', 'https:'].includes(u.protocol)) process.exit(1); "
        "process.stdout.write(u.href); } catch { process.exit(1); }"
    )
    try:
        result = subprocess.run(
            [resolve_node_executable(), "-e", script],
            input=raw,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise CrawlError(f"Could not validate URL: {exc}") from exc
    if result.returncode != 0:
        raise CrawlError("Invalid URL: expected an absolute HTTP or HTTPS URL")
    return result.stdout


def _parse_number(
    raw: str | None, name: str, minimum: int, default: int, *, maximum: int | None = None
) -> int:
    if raw is None:
        return default
    expected = (
        f"an integer >= {minimum}"
        if maximum is None
        else f"an integer between {minimum} and {maximum}"
    )
    if not raw.isascii() or not raw.isdigit():
        raise CrawlError(f"Invalid {name}: expected {expected}")
    try:
        number = int(raw)
    except ValueError as exc:
        raise CrawlError(f"Invalid {name}: integer is too large") from exc
    if number < minimum or (maximum is not None and number > maximum):
        raise CrawlError(f"Invalid {name}: expected {expected}")
    return number


def _parse_seconds(raw: str | None, name: str) -> float:
    if raw is None:
        return 0.0
    if re.fullmatch(_NUMBER_PATTERN, raw) is None:
        raise CrawlError(f"Invalid {name}: expected a finite number >= 0")
    seconds = float(raw)
    if not math.isfinite(seconds):
        raise CrawlError(f"Invalid {name}: expected a finite number >= 0")
    return seconds


def compile_pattern(pattern: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern)
    except (re.error, OverflowError, RecursionError) as exc:
        raise ValueError(str(exc)) from exc


def _compile_option_pattern(raw: str | None, label: str) -> re.Pattern[str] | None:
    if raw is None:
        return None
    try:
        return compile_pattern(raw)
    except ValueError as exc:
        raise CrawlError(f"Invalid {label}: {exc}") from exc


async def execute_crawl(
    session: SharedBrowserSession,
    options: CrawlOptions,
    *,
    deadline: float | None = None,
    progress: CrawlProgress | None = None,
    output_root: Path | None = None,
) -> CrawlProgress:
    check_deadline(deadline)
    directory = None
    if options.output_dir is not None:
        directory = await asyncio.to_thread(
            prepare_page_directory, options.output_dir, output_root, deadline
        )
        check_deadline(deadline)
    await session.ensure_started()
    check_deadline(deadline)
    if session.browser is None:
        raise CrawlError("Shared browser disconnected")
    context = await session.browser.new_context(service_workers="block")
    try:
        await context.add_init_script("""navigation.addEventListener('navigate', event => {
            if (!event.destination.sameDocument) event.preventDefault();
        });
        window.open = () => null;""")
        page = await context.new_page()
        start_url: str = await page.evaluate("url => new URL(url).href", options.url)
        check_deadline(deadline)
        host = urlsplit(start_url).hostname or ""
        host_pattern = options.host_pattern or re.compile(
            r"^(www\.)?" + re.escape(host.removeprefix("www.")) + r"$"
        )
        crawler = _Crawler(context, options, host_pattern, deadline=deadline, progress=progress)
        if not await crawler.is_allowed(start_url):
            return crawler.progress
        await context.route("**/*", crawler.route)
        await crawler.run(page, start_url, directory)
        return crawler.progress
    finally:
        await close_context_safely(context)


def _extract_markdown(html: str, url: str) -> tuple[str | None, str | None]:
    from stealthweb.fetch.camoufox_backend import extract_html_markdown

    return extract_html_markdown(html, url)


class _Crawler:
    def __init__(
        self,
        context: BrowserContext,
        options: CrawlOptions,
        host_pattern: re.Pattern[str],
        *,
        deadline: float | None = None,
        progress: CrawlProgress | None = None,
    ) -> None:
        self.context = context
        self.options = options
        self.host_pattern = host_pattern
        self.deadline = deadline
        self.progress = progress or CrawlProgress(format=options.format)
        self.robots = Robots(interval_sec=options.interval_sec)
        self.robots_allowed: set[str] = set()
        self.visited: set[str] = set()
        self.pending: deque[Candidate] = deque()
        self.queued: set[str] = set()
        self.visits: dict[Page, _PageVisit] = {}

    def is_internal(self, url: str) -> bool:
        host = urlsplit(url).hostname or ""
        return self.host_pattern.search(host) is not None

    def classify(self, url: str, parent: Depth, *, root_redirect: bool = False) -> Depth:
        if self.is_internal(url):
            return Depth(parent.internal + (0 if root_redirect else 1), parent.external)
        return Depth(parent.internal, parent.external + 1)

    async def is_allowed(self, url: str) -> bool:
        check_deadline(self.deadline)
        if self.options.respect_robots and url not in self.robots_allowed:
            allowed = await self.robots.allows(url)
            check_deadline(self.deadline)
            if not allowed:
                return False
            self.robots_allowed.add(url)
        return True

    def is_within_depth(self, url: str, depth: Depth) -> bool:
        if self.is_internal(url):
            return depth.internal <= self.options.depth
        return (
            self.options.external_depth is not None
            and depth.external <= self.options.external_depth
        )

    def passes_url_filter(self, url: str) -> bool:
        include = self.options.include_url_pattern
        exclude = self.options.exclude_url_pattern
        if include is not None and include.search(url) is None:
            return False
        return exclude is None or exclude.search(url) is None

    def may_visit(self, url: str, depth: Depth) -> bool:
        return self.is_within_depth(url, depth) and self.passes_url_filter(url)

    async def route(self, route: Route) -> None:
        request = route.request
        if not request.is_navigation_request():
            await route.continue_()
            return
        try:
            frame = request.frame
            visit = self.visits.get(frame.page)
            is_iframe = frame.parent_frame is not None
        except PlaywrightError:
            await route.abort()
            return
        if visit is None:
            await route.abort()
        elif is_iframe:
            await visit.continue_iframe_navigation(route, frame)
        elif visit.allow_navigation:
            visit.allow_navigation = False
            await visit.fetch_document(route)
        else:
            await route.abort()

    async def run(self, start_page: Page, start_url: str, directory: PageDirectory | None) -> None:
        self.queued.add(start_url)
        self.pending.append(Candidate(start_url, Depth(), None))
        count = 0
        while self.pending and count < self.options.limit:
            is_start = count == 0
            size = min(self.options.concurrency, self.options.limit - count)
            visits = await self.next_wave(size, start_page if is_start else None)
            count += len(visits)
            await self.run_wave(visits, directory)

    async def next_wave(self, size: int, first_page: Page | None) -> list[_PageVisit]:
        visits: list[_PageVisit] = []
        while self.pending and len(visits) < size:
            candidate = self.pending.popleft()
            self.queued.remove(candidate.url)
            if candidate.url in self.visited:
                continue
            check_deadline(self.deadline)
            page = (
                first_page
                if first_page is not None and not visits
                else await self.context.new_page()
            )
            self.visited.add(candidate.url)
            visit = _PageVisit(self, page, candidate)
            self.visits[page] = visit
            visits.append(visit)
        return visits

    async def run_wave(self, visits: list[_PageVisit], directory: PageDirectory | None) -> None:
        tasks = [asyncio.create_task(visit.run()) for visit in visits]
        try:
            for visit, task in zip(visits, tasks):
                await self.finish_visit(visit, task, directory)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.record_remaining_pages(visits, directory)

    async def finish_visit(
        self, visit: _PageVisit, task: asyncio.Task[None], directory: PageDirectory | None
    ) -> None:
        try:
            await task
        except DeadlineExceededError:
            raise
        except Exception as exc:
            message = " ".join(str(exc).split())
            if visit.is_start:
                raise CrawlError(f"Crawl failed: {visit.candidate.url}: {message}") from exc
            print(f"Warning: {visit.candidate.url}: {message}", file=sys.stderr)
            return
        document = visit.take_document()
        if document is not None:
            check_deadline(self.deadline)
            await self.record_page(document, directory)

    async def record_page(self, document: tuple[str, str], directory: PageDirectory | None) -> None:
        url, body = document
        if directory is None:
            self.progress.pages.append({"url": url, "body": body})
            return
        await asyncio.to_thread(directory.save, self.progress, url, body)

    async def record_remaining_pages(
        self, visits: list[_PageVisit], directory: PageDirectory | None
    ) -> None:
        if directory is not None:
            return
        for visit in visits:
            document = visit.take_document()
            if document is not None:
                await self.record_page(document, directory)


class _PageVisit:
    def __init__(self, crawler: _Crawler, page: Page, candidate: Candidate) -> None:
        self.crawler = crawler
        self.page = page
        self.candidate = candidate
        self.started_frames: set[Frame] = set()
        self.allow_navigation = False
        self.redirect: str | None = None
        self.route_error: Exception | None = None
        self.request_started: asyncio.Event
        self.document: tuple[str, str] | None = None
        self.discovered: list[tuple[str, str, Candidate]] = []

    def take_document(self) -> tuple[str, str] | None:
        document, self.document = self.document, None
        return document

    @property
    def is_start(self) -> bool:
        return self.candidate.parent_depth is None

    async def run(self) -> None:
        try:
            self.document = await self.read()
        finally:
            self.publish()
            self.crawler.visits.pop(self.page, None)
            with suppress(PlaywrightError):
                await self.page.close()

    async def read(self) -> tuple[str, str] | None:
        try:
            document = await self.open_page()
        except TimeoutError as exc:
            raise CrawlError("timeout") from exc
        if document is None:
            return None
        found_on, depth = document
        for state in ("load", "networkidle"):
            try:
                await self.page.wait_for_load_state(state, timeout=5000)
            except PlaywrightTimeoutError:
                pass
        if is_fetch_challenge(await self.page.content()):
            raise CrawlError(f"{self.page.url}: captcha")
        await self.collect_links(depth, found_on)
        last_height = await self.page.evaluate("document.documentElement.scrollHeight")
        stable_at_bottom = 0
        for _ in range(20):
            check_deadline(self.crawler.deadline)
            await self.page.evaluate("window.scrollBy(0, window.innerHeight)")
            await self.wait_for_scroll(last_height)
            await self.collect_links(depth, found_on)
            height, bottom = await self.page.evaluate(
                "() => [document.documentElement.scrollHeight, window.scrollY + window.innerHeight >= document.documentElement.scrollHeight]"
            )
            stable_at_bottom = stable_at_bottom + 1 if bottom and height == last_height else 0
            last_height = height
            if stable_at_bottom >= 2:
                break

        if self.crawler.options.format == "links":
            return None
        check_deadline(self.crawler.deadline)
        html = await self.page.content()
        url = self.page.url
        if is_fetch_challenge(html):
            raise CrawlError(f"{url}: captcha")
        if self.crawler.options.format == "html":
            return url, html
        title, body = await asyncio.to_thread(_extract_markdown, html, url)
        return url, format_camoufox_markdown(url, body or "", title)

    async def wait_for_scroll(self, last_height: int) -> None:
        with anyio.move_on_after(SCROLL_MAX_WAIT_SEC) as wait:
            stable_since = anyio.current_time()
            is_idle = False
            while True:
                check_deadline(self.crawler.deadline)
                now = anyio.current_time()
                wait_sec = SCROLL_STEP_WAIT_SEC if is_idle else SCROLL_NETWORKIDLE_WAIT_SEC
                remaining = min(stable_since + wait_sec, wait.deadline) - now
                if remaining <= 0:
                    return
                interval = min(SCROLL_HEIGHT_POLL_SEC, remaining)
                if is_idle:
                    await asyncio.sleep(interval)
                else:
                    try:
                        await self.page.wait_for_load_state("networkidle", timeout=interval * 1000)
                        is_idle = True
                    except PlaywrightTimeoutError:
                        pass

                height = await self.page.evaluate("document.documentElement.scrollHeight")
                if height != last_height:
                    last_height = height
                    stable_since = anyio.current_time()
                    is_idle = False

    async def open_page(self) -> tuple[str, Depth] | None:
        candidate = self.candidate
        url = candidate.url
        depth = candidate.depth
        crawler = self.crawler
        loop = asyncio.get_running_loop()
        remaining_sec = 30.0
        while True:
            request_started = await crawler.robots.reserve_page_start(url)
            try:
                check_deadline(crawler.deadline)
                self.request_started = request_started
                navigation_started_at = loop.time()
                async with asyncio.timeout(remaining_sec):
                    target = await self.navigate(url)
            finally:
                request_started.set()
            remaining_sec -= loop.time() - navigation_started_at
            if target is None:
                return url, depth
            parsed = urlsplit(target)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise CrawlError(f"redirect to invalid URL: {target}")
            depth = crawler.classify(
                target,
                candidate.parent_depth or Depth(),
                root_redirect=self.is_start,
            )
            allowed = await crawler.is_allowed(target)
            if not crawler.is_within_depth(target, depth):
                raise CrawlError(f"redirect outside crawl range: {target}")
            if not crawler.passes_url_filter(target):
                raise CrawlError(f"redirect excluded by URL filter: {target}")
            if not allowed or target in crawler.visited:
                return None
            crawler.visited.add(target)
            url = target

    async def navigate(self, url: str) -> str | None:
        self.redirect = None
        self.route_error = None
        self.allow_navigation = True
        response = None
        try:
            response = await self.page.goto(url, wait_until="domcontentloaded", timeout=30000)
        except PlaywrightError as exc:
            if self.redirect is None:
                raise CrawlError(f"{url}: {self.route_error or exc}") from exc
        finally:
            self.allow_navigation = False
        if self.redirect is not None:
            return await self.page.evaluate(
                """([location, base]) => {
                    const target = new URL(location, base);
                    if (!location.includes('#')) target.hash = new URL(base).hash;
                    return target.href;
                }""",
                [self.redirect, url],
            )
        if response is not None and 400 <= response.status <= 599:
            raise CrawlError(f"{url}: http {response.status}")
        return None

    async def collect_links(self, parent: Depth, found_on: str) -> None:
        links: list[tuple[str, str]] = await self.page.evaluate(
            """() => {
                const links = [];
                for (const element of document.querySelectorAll('a[href]')) {
                    try {
                        const url = new URL(element.getAttribute('href'), element.baseURI);
                        if (url.protocol === 'http:' || url.protocol === 'https:') {
                            const text = element.checkVisibility()
                                ? element.innerText ?? element.textContent ?? ''
                                : '';
                            links.push([url.href, text]);
                        }
                    } catch {}
                }
                return links;
            }"""
        )
        for url, text in links:
            if not await self.crawler.is_allowed(url):
                continue
            depth = self.crawler.classify(url, parent)
            self.discovered.append(
                (" ".join(text.split()), found_on, Candidate(url, depth, parent))
            )

    def publish(self) -> None:
        crawler = self.crawler
        rejected: set[Candidate] = set()
        for text, found_on, candidate in self.discovered:
            url = candidate.url
            crawler.progress.links[url, text, found_on] = None
            if url in crawler.queued or url in crawler.visited or candidate in rejected:
                continue
            if not crawler.may_visit(url, candidate.depth):
                rejected.add(candidate)
                continue
            crawler.queued.add(url)
            crawler.pending.append(candidate)

    async def continue_iframe_navigation(self, route: Route, frame: Frame) -> None:
        if frame in self.started_frames:
            await route.abort()
            return
        self.started_frames.add(frame)
        await route.continue_()

    async def fetch_document(self, route: Route) -> None:
        try:
            self.crawler.robots.record_page_start(route.request.url)
            self.request_started.set()
            response = await route.fetch(max_redirects=0, timeout=30000)
            try:
                location = response.headers.get("location")
                if response.status in (301, 302, 303, 307, 308) and location is not None:
                    self.redirect = location
                    await route.abort()
                else:
                    await route.fulfill(response=response)
            finally:
                await response.dispose()
        except PlaywrightError as exc:
            self.route_error = exc
            try:
                await route.abort()
            except PlaywrightError:
                pass
