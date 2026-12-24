from __future__ import annotations

import asyncio
import re
import subprocess
import sys
from collections import deque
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
    from playwright.async_api import Frame, Page, Route

    from stealthweb.args import CrawlCommand
    from stealthweb.browser.session import SharedBrowserSession


SCROLL_STEP_WAIT_SEC = 0.5
SCROLL_NETWORKIDLE_WAIT_SEC = 2.0
SCROLL_MAX_WAIT_SEC = 5.0
SCROLL_HEIGHT_POLL_SEC = 0.05


@dataclass(frozen=True)
class CrawlOptions:
    url: str
    depth: int
    external_depth: int | None
    host_pattern: re.Pattern[str] | None
    limit: int
    respect_robots: bool = False
    format: str = "markdown"
    output_dir: str | None = None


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

    try:
        pattern = (
            compile_host_pattern(command.internal_host_regex)
            if command.internal_host_regex is not None
            else None
        )
    except ValueError as exc:
        raise CrawlError(f"Invalid internal host regex: {exc}") from exc

    return CrawlOptions(
        url=url,
        depth=_parse_number(command.depth, "--depth", 1, 2),
        external_depth=(
            _parse_number(command.external_depth, "--external-depth", 1, 0)
            if command.external_depth is not None
            else None
        ),
        host_pattern=pattern,
        limit=_parse_number(command.limit, "--limit", 1, 100),
        respect_robots=command.respect_robots,
        format=command.format,
        output_dir=command.output_dir,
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


def _parse_number(raw: str | None, name: str, minimum: int, default: int) -> int:
    if raw is None:
        return default
    if not raw.isascii() or not raw.isdigit():
        raise CrawlError(f"Invalid {name}: expected an integer >= {minimum}")
    try:
        number = int(raw)
    except ValueError as exc:
        raise CrawlError(f"Invalid {name}: integer is too large") from exc
    if number < minimum:
        raise CrawlError(f"Invalid {name}: expected an integer >= {minimum}")
    return number


def compile_host_pattern(pattern: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern)
    except (re.error, OverflowError, RecursionError) as exc:
        raise ValueError(str(exc)) from exc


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
        crawler = _Crawler(page, options, host_pattern, deadline=deadline, progress=progress)
        if not await crawler.is_allowed(start_url):
            return crawler.progress
        await context.route("**/*", crawler.route)
        await crawler.run(start_url, directory)
        return crawler.progress
    finally:
        await close_context_safely(context)


def _extract_markdown(html: str, url: str) -> tuple[str | None, str | None]:
    from stealthweb.fetch.camoufox_backend import extract_html_markdown

    return extract_html_markdown(html, url)


class _Crawler:
    def __init__(
        self,
        page: Page,
        options: CrawlOptions,
        host_pattern: re.Pattern[str],
        *,
        deadline: float | None = None,
        progress: CrawlProgress | None = None,
    ) -> None:
        self.page = page
        self.options = options
        self.host_pattern = host_pattern
        self.deadline = deadline
        self.progress = progress or CrawlProgress(format=options.format)
        self.robots = Robots() if options.respect_robots else None
        self.robots_allowed: set[str] = set()
        self.visited: set[str] = set()
        self.pending: deque[Candidate] = deque()
        self.queued: set[str] = set()
        self.started_frames: set[Frame] = set()
        self.allow_navigation = False
        self.redirect: str | None = None
        self.route_error: Exception | None = None

    def is_internal(self, url: str) -> bool:
        host = urlsplit(url).hostname or ""
        return self.host_pattern.search(host) is not None

    def classify(self, url: str, parent: Depth, *, root_redirect: bool = False) -> Depth:
        if self.is_internal(url):
            return Depth(parent.internal + (0 if root_redirect else 1), parent.external)
        return Depth(parent.internal, parent.external + 1)

    async def is_allowed(self, url: str) -> bool:
        check_deadline(self.deadline)
        if self.robots is not None and url not in self.robots_allowed:
            allowed = await self.robots.allows(url)
            check_deadline(self.deadline)
            if not allowed:
                return False
            self.robots_allowed.add(url)
        return True

    def may_visit(self, url: str, depth: Depth) -> bool:
        if self.is_internal(url):
            return depth.internal <= self.options.depth
        return (
            self.options.external_depth is not None
            and depth.external <= self.options.external_depth
        )

    async def route(self, route: Route) -> None:
        request = route.request
        if not request.is_navigation_request():
            await route.continue_()
            return
        try:
            frame = request.frame
            if frame.page == self.page and frame.parent_frame is not None:
                if frame not in self.started_frames:
                    self.started_frames.add(frame)
                    await route.continue_()
                else:
                    await route.abort()
                return
            is_main = frame == self.page.main_frame
        except PlaywrightError:
            is_main = False
        if not is_main or not self.allow_navigation:
            await route.abort()
            return
        self.allow_navigation = False
        try:
            if self.robots is not None:
                self.robots.record_page_start(request.url)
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

    async def run(self, start_url: str, directory: PageDirectory | None) -> None:
        self.queued.add(start_url)
        self.pending.append(Candidate(start_url, Depth(), None))
        count = 0
        while self.pending and count < self.options.limit:
            candidate = self.pending.popleft()
            self.queued.remove(candidate.url)
            if candidate.url in self.visited:
                continue
            check_deadline(self.deadline)
            count += 1
            try:
                if count > 1:
                    await self.page.close()
                    self.started_frames.clear()
                    self.page = await self.page.context.new_page()
                page = await self.visit(candidate)
            except DeadlineExceededError:
                raise
            except Exception as exc:
                self.visited.add(candidate.url)
                message = " ".join(str(exc).split())
                if count == 1:
                    raise CrawlError(f"Crawl failed: {candidate.url}: {message}") from exc
                print(f"Warning: {candidate.url}: {message}", file=sys.stderr)
                continue
            if page is not None:
                check_deadline(self.deadline)
                url, body = page
                if directory is None:
                    self.progress.pages.append({"url": url, "body": body})
                else:
                    await asyncio.to_thread(directory.save, self.progress, url, body)

    async def visit(self, candidate: Candidate) -> tuple[str, str] | None:
        try:
            document = await self.open_page(candidate)
        except TimeoutError as exc:
            raise CrawlError("timeout") from exc
        if document is None:
            return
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
            check_deadline(self.deadline)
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

        if self.options.format == "links":
            return None
        check_deadline(self.deadline)
        html = await self.page.content()
        url = self.page.url
        if is_fetch_challenge(html):
            raise CrawlError(f"{url}: captcha")
        if self.options.format == "html":
            return url, html
        title, body = await asyncio.to_thread(_extract_markdown, html, url)
        return url, format_camoufox_markdown(url, body or "", title)

    async def wait_for_scroll(self, last_height: int) -> None:
        with anyio.move_on_after(SCROLL_MAX_WAIT_SEC) as wait:
            stable_since = anyio.current_time()
            is_idle = False
            while True:
                check_deadline(self.deadline)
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

    async def open_page(self, candidate: Candidate) -> tuple[str, Depth] | None:
        url = candidate.url
        depth = candidate.depth
        loop = asyncio.get_running_loop()
        remaining_sec = 30.0
        while True:
            if self.robots is not None:
                await self.robots.wait_for_page(url)
            check_deadline(self.deadline)
            self.visited.add(url)
            started = loop.time()
            async with asyncio.timeout(remaining_sec):
                target = await self.navigate(url)
            remaining_sec -= loop.time() - started
            if target is None:
                return url, depth
            parsed = urlsplit(target)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise CrawlError(f"redirect to invalid URL: {target}")
            depth = self.classify(
                target,
                candidate.parent_depth or Depth(),
                root_redirect=candidate.parent_depth is None,
            )
            allowed = await self.is_allowed(target)
            if not self.may_visit(target, depth):
                raise CrawlError(f"redirect outside crawl range: {target}")
            if not allowed or target in self.visited:
                return None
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
            if not await self.is_allowed(url):
                continue
            self.progress.links[url, " ".join(text.split()), found_on] = None
            depth = self.classify(url, parent)
            if url not in self.queued and url not in self.visited and self.may_visit(url, depth):
                self.queued.add(url)
                self.pending.append(Candidate(url, depth, parent))
