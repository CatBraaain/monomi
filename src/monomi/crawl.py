from __future__ import annotations

import asyncio
import math
import re
import secrets
import subprocess
import sys
from collections import deque
from contextlib import nullcontext, suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError

from monomi.browser.render import (
    PageChallenge,
    PageDocuments,
    ScrollNavigationTimeout,
    check_challenge,
    wait_for_settled_snapshot,
    watch_documents,
)
from monomi.browser.session import (
    PAGE_OPERATION_ERRORS,
    close_context_safely,
    finish_before_cancelling,
    is_browser_disconnect_error,
)
from monomi.crawl_output import CrawlError, CrawlProgress, PageDirectory, prepare_page_directory
from monomi.fetch.format import format_camoufox_markdown
from monomi.robots import Robots
from monomi.serve.playwright_node import resolve_node_executable
from monomi.signals import DeadlineExceededError, check_deadline

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext, ConsoleMessage, Page, Request, Response, Route

    from monomi.args import CrawlCommand
    from monomi.browser.session import SharedBrowserSession


MAX_CONCURRENCY = 4
_OPEN_TIMEOUT_SEC = 30.0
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
    timeout_sec: float | None = None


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
        timeout_sec=(
            crawl_timeout_sec(_parse_number(command.timeout, "--timeout", 1, 0))
            if command.timeout is not None
            else None
        ),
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


def crawl_timeout_sec(seconds: int) -> float:
    try:
        return float(seconds)
    except OverflowError:
        return math.inf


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
    context = await session.browser.new_context()
    try:
        page = await context.new_page()
        start_url: str = await page.evaluate("url => new URL(url).href", options.url)
        check_deadline(deadline)
        host = urlsplit(start_url).hostname or ""
        host_pattern = options.host_pattern or re.compile(
            r"^(www\.)?" + re.escape(host.removeprefix("www.")) + r"$"
        )
        crawler = _Crawler(context, options, host_pattern, deadline=deadline, progress=progress)
        try:
            if not await crawler.is_allowed(start_url):
                return crawler.progress
            await context.add_init_script(_navigation_script(crawler.navigation_prefix))
            await context.route("**/*", crawler.route)
            await crawler.run(page, start_url, directory)
            return crawler.progress
        finally:
            if options.respect_robots:
                _, cancelled = await finish_before_cancelling(crawler.robots.aclose())
                if cancelled is not None:
                    raise cancelled
    finally:
        await close_context_safely(context)


def _navigation_script(prefix: str) -> str:
    return """(() => {
        if (window !== top) return;
        Object.defineProperty(document, Symbol.for('monomi.url'), {value: location.href});
        const notify = console.debug.bind(console);
        if (performance.getEntriesByType('navigation')[0]?.redirectCount > 0) {
            notify('PREFIXredirect');
        }
        if (!window.navigation) return;

        const listen = window.addEventListener.bind(window);
        function getter(prototype, name) {
            return Function.call.bind(Object.getOwnPropertyDescriptor(prototype, name).get);
        }
        const destination = getter(NavigateEvent.prototype, 'destination');
        const sameDocument = getter(NavigationDestination.prototype, 'sameDocument');
        const url = getter(NavigationDestination.prototype, 'url');
        let directURL;
        function reportDestination(event) {
            if (event.isTrusted && directURL) notify('PREFIX' + directURL);
        }
        listen('pagehide', reportDestination, true);
        navigation.addEventListener('navigate', event => {
            if (!event.isTrusted) return;
            const target = destination(event);
            if (sameDocument(target)) return;
            directURL = url(target);
            listen('pagehide', reportDestination, true);
        }, true);
    })();""".replace("PREFIX", prefix)


def _extract_markdown(html: str, url: str) -> tuple[str | None, str | None]:
    from monomi.fetch.camoufox_backend import extract_html_markdown

    return extract_html_markdown(html, url)


async def _read_document_snapshot(page: Page) -> tuple[str, str] | None:
    document = await page.evaluate_handle("document")
    try:
        html = await page.content()
        if not await document.evaluate("original => original === document"):
            return None
        return page.url, html
    finally:
        await document.dispose()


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
        self.robots = Robots(interval_sec=options.interval_sec, deadline=deadline)
        self.robots_allowed: set[str] = set()
        self.visited: set[str] = set()
        self.pending: deque[Candidate] = deque()
        self.queued: set[str] = set()
        self.visits: dict[Page, _PageVisit] = {}
        self.navigation_prefix = secrets.token_hex(32) + ":"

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
        except PlaywrightError:
            # A new tab's first request can precede its frame.
            await route.continue_()
            return
        if frame.parent_frame is not None or frame.page not in self.visits:
            await route.continue_()
            return
        visit = self.visits[frame.page]
        if request is visit.initial_request:
            visit.navigation_urls[request] = visit.candidate.url
        started = await visit.reserve_route(request)
        try:
            if frame.page not in self.visits:
                await route.abort()
                return
            await route.continue_()
            self.robots.record_page_start(request.url)
        finally:
            started.set()

    async def run(self, start_page: Page, start_url: str, directory: PageDirectory | None) -> None:
        self.queued.add(start_url)
        self.pending.append(Candidate(start_url, Depth(), None))
        count = 0
        while self.pending and count < self.options.limit:
            is_start = count == 0
            size = min(self.options.concurrency, self.options.limit - count)
            visits, selected = await self.next_wave(size, start_page if is_start else None)
            count += selected
            await self.run_wave(visits, directory)

    async def next_wave(self, size: int, first_page: Page | None) -> tuple[list[_PageVisit], int]:
        visits: list[_PageVisit] = []
        selected = 0
        while self.pending and selected < size:
            candidate = self.pending.popleft()
            self.queued.remove(candidate.url)
            if candidate.url in self.visited:
                continue
            check_deadline(self.deadline)
            selected += 1
            self.visited.add(candidate.url)
            if first_page is not None and selected == 1:
                page = first_page
            else:
                try:
                    page = await self.context.new_page()
                except PAGE_OPERATION_ERRORS as exc:
                    if not is_browser_disconnect_error(exc):
                        raise
                    print(f"Warning: {_visit_failure_message(candidate, exc)}", file=sys.stderr)
                    continue
            visits.append(_PageVisit(self, page, candidate))
        return visits, selected

    async def run_wave(self, visits: list[_PageVisit], directory: PageDirectory | None) -> None:
        tasks = [asyncio.create_task(visit.run()) for visit in visits]

        async def finish_wave() -> None:
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.record_remaining_pages(visits, directory)

        try:
            for visit, task in zip(visits, tasks):
                await self.finish_visit(visit, task, directory)
        finally:
            for task in tasks:
                task.cancel()
            _, cancelled = await finish_before_cancelling(finish_wave())
            if cancelled is not None:
                raise cancelled

    async def finish_visit(
        self, visit: _PageVisit, task: asyncio.Task[None], directory: PageDirectory | None
    ) -> None:
        try:
            await task
        except DeadlineExceededError:
            raise
        except Exception as exc:
            message = _visit_failure_message(visit.candidate, exc)
            if visit.is_start:
                raise CrawlError(f"Crawl failed: {message}") from exc
            print(f"Warning: {message}", file=sys.stderr)
            return
        check_deadline(self.deadline)
        document = visit.take_document()
        if document is not None:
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


def _visit_failure_message(candidate: Candidate, exc: Exception) -> str:
    reason = " ".join(str(exc).split())
    return f"{candidate.url}: {reason}"


class _AlreadyVisited(Exception):
    pass


class _PageOpenError(CrawlError):
    pass


class _PageVisit:
    def __init__(self, crawler: _Crawler, page: Page, candidate: Candidate) -> None:
        self.crawler = crawler
        self.candidate = candidate
        self.document: tuple[str, str] | None = None
        self.discovered: dict[tuple[str, str, str], None] = {}
        self.candidates: dict[tuple[str, Depth], Candidate] = {}
        self.previous_redirects: set[str] = set()
        self.attach_page(page)

    def attach_page(self, page: Page) -> None:
        self.page = page
        self.crawler.visits[page] = self
        self.navigation_urls: dict[Request, str] = {}
        self.redirected_requests: set[Request] = set()
        self.automatic_destinations: dict[str, str] = {}
        self.redirects: set[str] = set()
        self.documents = PageDocuments(page)
        self.responses = watch_documents(page)
        self.initial_request: Request | None = None
        self.pending_document: Request | None = None
        self.open_timeout: asyncio.Timeout | None = None
        page.on("request", self.record_request)
        page.on("response", self.record_response)
        page.on("console", self.record_navigation)

    def record_request(self, request: Request) -> None:
        if not request.is_navigation_request() or request.frame != self.page.main_frame:
            return
        self.pending_document = request
        if self.initial_request is None:
            self.initial_request = request

    async def reserve_route(self, request: Request) -> asyncio.Event:
        timeout = self.open_timeout
        deadline = timeout.when() if timeout is not None and not timeout.expired() else None
        loop = asyncio.get_running_loop()
        wait_started = loop.time()
        if timeout is not None and deadline is not None:
            timeout.reschedule(None)
        try:
            if request is not self.initial_request and self.crawler.options.respect_robots:
                await self.crawler.robots.load_rules(request.url)
            return await self.crawler.robots.reserve_page_start(request.url)
        finally:
            if timeout is not None and deadline is not None and self.open_timeout is timeout:
                timeout.reschedule(deadline + (loop.time() - wait_started))

    def record_response(self, response: Response) -> None:
        request = response.request
        if not request.is_navigation_request() or response.frame != self.page.main_frame:
            return
        if request.redirected_from is not None:
            return
        if request is self.initial_request and request not in self.navigation_urls:
            return
        # A cold connection can delay the actual request after route.continue_().
        # Account for that delay without counting time spent waiting for the response.
        timing = request.timing
        if 0 <= timing["requestStart"] <= timing["responseStart"]:
            elapsed_sec = (timing["responseStart"] - timing["requestStart"]) / 1000
            self.crawler.robots.record_page_start(request.url, elapsed_sec=elapsed_sec)

    def record_navigation(self, message: ConsoleMessage) -> None:
        prefix = self.crawler.navigation_prefix
        request = self.pending_document
        if (
            request is None
            or message.page != self.page
            or message.worker is not None
            or message.type != "debug"
            or not message.text.startswith(prefix)
        ):
            return
        if message.text == prefix + "redirect":
            self.pending_document = None
            if request is self.initial_request or request in self.navigation_urls:
                self.redirected_requests.add(request)
            return
        direct_url = message.text[len(prefix) :]
        try:
            parsed = urlsplit(direct_url)
        except ValueError:
            return
        if parsed.scheme in ("http", "https") and parsed.hostname:
            self.navigation_urls[request] = direct_url

    def take_document(self) -> tuple[str, str] | None:
        document, self.document = self.document, None
        return document

    @property
    def is_start(self) -> bool:
        return self.candidate.parent_depth is None

    async def run(self) -> None:
        try:
            try:
                await self.run_attempt()
            except (_PageOpenError, PageChallenge):
                check_deadline(self.crawler.deadline)
                self.previous_redirects = self.redirects
                self.attach_page(await self.crawler.context.new_page())
                await self.run_attempt()
        except _AlreadyVisited:
            return
        finally:
            self.publish()

    async def run_attempt(self) -> None:
        try:
            document = await self.read()
            check_deadline(self.crawler.deadline)
            self.document = document
        finally:
            self.crawler.visits.pop(self.page, None)
            with suppress(PlaywrightError):
                await self.page.close()

    async def read(self) -> tuple[str, str] | None:
        found_on = await self.open_page()
        try:
            url, html = await wait_for_settled_snapshot(
                self.documents,
                self.crawler.deadline,
                read_snapshot=_read_document_snapshot,
                collect_links=partial(self.collect_links, self.candidate.depth, found_on),
            )
        except ScrollNavigationTimeout as exc:
            await self.check_navigations()
            raise _PageOpenError("timeout") from exc
        except PageChallenge:
            await self.check_navigations()
            raise

        await self.check_navigations()
        if self.crawler.options.format == "links":
            return None
        check_deadline(self.crawler.deadline)
        if self.crawler.options.format == "html":
            return url, html
        title, body = await asyncio.to_thread(_extract_markdown, html, url)
        return url, format_camoufox_markdown(url, body or "", title)

    async def open_page(self) -> str:
        crawler = self.crawler
        url = self.candidate.url
        skipped = await crawler.robots.reserve_open(url)
        dispatched = asyncio.Event()
        try:
            check_deadline(crawler.deadline)
            async with asyncio.timeout(_OPEN_TIMEOUT_SEC) as self.open_timeout:
                asyncio.get_running_loop().call_soon(dispatched.set)
                response = await self.page.goto(url, wait_until="domcontentloaded", timeout=0)
        except PAGE_OPERATION_ERRORS as exc:
            if is_browser_disconnect_error(exc):
                raise
            await self.check_navigations()
            reason = "timeout" if isinstance(exc, TimeoutError) else f"{url}: {exc}"
            raise _PageOpenError(reason) from exc
        finally:
            self.open_timeout = None
            if not dispatched.is_set() and self.initial_request is None:
                skipped.set()
        if response is None:
            return url
        if self.responses and await self.responses[0][1] is response:
            url, _ = self.responses.popleft()
        self.check_response(response, url)
        return url

    async def check_navigations(self) -> None:
        for _ in range(len(self.responses)):
            url, navigation = self.responses.popleft()
            response = await navigation
            if response is not None:
                self.automatic_destinations[url] = self.check_response(response, url)
        error = self.documents.http_error
        if error is not None:
            raise CrawlError(f"{error.url}: http {error.status}")

    def check_response(self, response: Response, url: str) -> str:
        request = response.request
        source = request
        while source.redirected_from is not None:
            source = source.redirected_from
        if source is self.initial_request:
            source_url = self.candidate.url
        else:
            source_url = self.navigation_urls.get(
                request, source.url if source is not request else url
            )
        if source is not request or source_url != url or request in self.redirected_requests:
            visited = self.crawler.visited
            visited.add(source_url)
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise CrawlError(f"redirect to invalid URL: {url}")
            if url in visited and url not in self.previous_redirects:
                raise _AlreadyVisited
            self.previous_redirects.discard(url)
            self.redirects.add(url)
            visited.add(url)
        if 400 <= response.status <= 599:
            raise CrawlError(f"{url}: http {response.status}")
        return source_url

    async def collect_links(self, parent: Depth, initial_url: str) -> None:
        await self.check_navigations()
        snapshot = await self.documents.read(
            self.page.evaluate,
            """() => {
                if (!document.documentElement) return null;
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
                return [document[Symbol.for('monomi.url')], document.documentElement.outerHTML, links];
            }""",
        )
        await self.check_navigations()
        if snapshot is None:
            return
        found_on, html, links = snapshot
        check_challenge(found_on, html)
        follow_links = True
        if found_on in self.automatic_destinations or found_on != initial_url:
            direct_url = self.automatic_destinations.get(found_on, found_on)
            parent = self.crawler.classify(
                direct_url, self.candidate.parent_depth or Depth(), root_redirect=self.is_start
            )
            is_http = urlsplit(direct_url).scheme in ("http", "https")
            follow_links = is_http and self.crawler.may_visit(direct_url, parent)
        prefetch = (
            self.crawler.robots.prefetch_rules(url for url, _ in links)
            if self.crawler.options.respect_robots
            else nullcontext()
        )
        async with prefetch:
            for url, text in links:
                if not await self.crawler.is_allowed(url):
                    continue
                link = (url, " ".join(text.split()), found_on)
                route = (url, parent)
                if follow_links and route not in self.candidates:
                    self.candidates[route] = Candidate(
                        url, self.crawler.classify(url, parent), parent
                    )
                self.discovered[link] = None

    def publish(self) -> None:
        crawler = self.crawler
        crawler.progress.links.update(self.discovered)
        for candidate in self.candidates.values():
            url = candidate.url
            if url in crawler.queued or url in crawler.visited:
                continue
            if not crawler.may_visit(url, candidate.depth):
                continue
            crawler.queued.add(url)
            crawler.pending.append(candidate)
