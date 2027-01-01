import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable, Generator, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal

import anyio
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page, Request, Response
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from monomi.browser.session import PAGE_OPERATION_ERRORS, is_browser_disconnect_error
from monomi.detect import is_akamai_challenge, is_fetch_challenge
from monomi.signals import check_deadline

PAGE_LOAD_WAIT_SEC = 5.0
NETWORKIDLE_WAIT_SEC = 5.0
CHALLENGE_POLL_INTERVAL_SEC = 0.25
INTERSTITIAL_WAIT_SEC = 10.0

_SCROLL_STEPS = range(20)
_SCROLL_HEIGHT = "document.documentElement?.scrollHeight"
SCROLL_STEP_WAIT_SEC = 0.5
SCROLL_NETWORKIDLE_WAIT_SEC = 2.0
SCROLL_MAX_WAIT_SEC = 5.0
SCROLL_NAVIGATION_TIMEOUT_SEC = 15.0
SCROLL_HEIGHT_POLL_SEC = 0.05


type _SnapshotReader = Callable[[Page], Awaitable[tuple[str, str] | None]]


class ScrollNavigationTimeout(TimeoutError):
    pass


class PageDocuments:
    def __init__(self, page: Page) -> None:
        self.page = page
        self.http_error: Response | None = None
        self._pending: Response | None = None
        self._awaiting_commit: Request | None = None
        self._scheme: str | None = None
        self._unconfirmed_at: float | None = None
        self._document_number = 0
        self._deadline: float | None = None
        self._scroll_scope: anyio.CancelScope | None = None
        self._ready = asyncio.Event()
        self._ready.set()
        page.on("request", self._on_request)
        page.on("response", self._on_response)
        page.on("framenavigated", self._on_navigation)
        page.on("domcontentloaded", self._on_loaded)
        page.on("close", lambda _: self._ready.set())
        page.on("crash", lambda _: self._ready.set())

    def _on_request(self, request: Request) -> None:
        if self._pending is not None and request.redirected_from is self._pending.request:
            self._pending = None
        if self._scroll_scope is None or not request.is_navigation_request():
            return
        if request.frame == self.page.main_frame:
            self._start_navigation(request)

    def _start_navigation(self, request: Request | None) -> None:
        if self._scroll_scope is None:
            return
        if self._deadline is None:
            self._deadline = anyio.current_time() + SCROLL_NAVIGATION_TIMEOUT_SEC
        self._awaiting_commit = request
        self._unconfirmed_at = None
        self._ready.clear()
        self._scroll_scope.deadline = self._deadline

    def _on_response(self, response: Response) -> None:
        if response.request.is_navigation_request() and response.frame == self.page.main_frame:
            if response.status in (204, 205):
                if self._scroll_scope is not None and response.request is self._awaiting_commit:
                    self._awaiting_commit = None
                    self._unconfirmed_at = anyio.current_time()
                    self._scroll_scope.deadline = float("inf")
                    self._ready.set()
                return
            self._pending = response
            if 400 <= response.status <= 599 and self.http_error is None:
                self.http_error = response

    def _on_navigation(self, frame: Frame) -> None:
        if frame != self.page.main_frame:
            return
        previous_scheme = self._scheme
        self._scheme = frame.url.partition(":")[0]
        if self._pending is not None:
            if self._pending.request is self._awaiting_commit:
                self._awaiting_commit = None
            self._pending = None
        elif previous_scheme is not None and self._scheme != previous_scheme:
            self._start_navigation(None)
        elif self._awaiting_commit is not None and self._awaiting_commit.failure is not None:
            self._awaiting_commit = None
        elif (
            self._scroll_scope is not None and self._ready.is_set() and self._unconfirmed_at is None
        ):
            self._unconfirmed_at = anyio.current_time()

    def _on_loaded(self, _page: Page) -> None:
        if self._scroll_scope is None or self._awaiting_commit is not None:
            return
        if self._unconfirmed_at is not None and self._deadline is None:
            self._deadline = self._unconfirmed_at + SCROLL_NAVIGATION_TIMEOUT_SEC
        self._unconfirmed_at = None
        self._document_number += 1
        if self._deadline is not None and anyio.current_time() > self._deadline:
            self._scroll_scope.cancel()
            return
        self._scroll_scope.deadline = float("inf")
        self._ready.set()

    @contextmanager
    def scrolling(self) -> Generator[None, None, None]:
        with anyio.CancelScope() as scope:
            self._scroll_scope = scope
            try:
                yield
            finally:
                self._scroll_scope = None
                self._awaiting_commit = None
                self._unconfirmed_at = None
                self._ready.set()
        if scope.cancel_called:
            raise ScrollNavigationTimeout

    async def _wait_for_document(self) -> None:
        while True:
            if not self._ready.is_set():
                await self._ready.wait()
                continue
            started_at = self._unconfirmed_at
            if started_at is None:
                return
            deadline = self._deadline or started_at + SCROLL_NAVIGATION_TIMEOUT_SEC
            try:
                async with asyncio.timeout_at(deadline):
                    await self.page.wait_for_load_state("domcontentloaded", timeout=0)
            except TimeoutError as exc:
                raise ScrollNavigationTimeout from exc
            if self._unconfirmed_at == started_at:
                self._unconfirmed_at = None

    async def read[**P, T](
        self, operation: Callable[P, Awaitable[T]], *args: P.args, **kwargs: P.kwargs
    ) -> T:
        await self._wait_for_document()
        while True:
            document_number = self._document_number
            result = await retry_on_navigation(operation, *args, **kwargs)
            await self._wait_for_document()
            if document_number == self._document_number:
                return result


def watch_documents(page: Page) -> deque[tuple[str, asyncio.Task[Response | None]]]:
    documents: deque[tuple[str, asyncio.Task[Response | None]]] = deque()
    pending: asyncio.Task[Response | None] | None = None

    def watch_next_navigation() -> None:
        nonlocal pending

        def record(url: str) -> bool:
            documents.append((url, task))
            watch_next_navigation()
            return True

        navigation = page.main_frame.expect_navigation(url=record, wait_until="commit", timeout=0)

        async def committed_response() -> Response | None:
            try:
                async with navigation as event:
                    return await event.value
            except PlaywrightError:
                if pending is task:
                    return None
                raise

        task = asyncio.create_task(committed_response())
        pending = task

    def on_response(response: Response) -> None:
        if not response.request.is_navigation_request() or response.frame != page.main_frame:
            return
        if pending is None or pending.done():
            watch_next_navigation()

    page.on("response", on_response)
    return documents


async def retry_on_navigation[**P, T](
    operation: Callable[P, Awaitable[T]], *args: P.args, **kwargs: P.kwargs
) -> T:
    # A document can be replaced during a DOM operation. Retry it on the new document, not the visit.
    try:
        return await operation(*args, **kwargs)
    except PlaywrightError as exc:
        message = str(exc)
        if "Execution context was destroyed" not in message and "page is navigating" not in message:
            raise
        return await operation(*args, **kwargs)


class PageChallenge(Exception):
    pass


class _AkamaiInterstitial(Exception):
    pass


@dataclass(frozen=True)
class _StageResult:
    snapshot: tuple[str, str] | None
    last_read_error: Exception | None = None
    saw_interstitial: bool = False


def is_timeout_error(exc: BaseException) -> bool:
    return isinstance(exc, (TimeoutError, PlaywrightTimeoutError)) or (
        type(exc).__name__ == "TimeoutError"
    )


def check_challenge(
    url: str, html: str, checker: Callable[[str], bool] = is_fetch_challenge
) -> None:
    if is_akamai_challenge(html):
        raise _AkamaiInterstitial
    if checker(html):
        raise PageChallenge(f"{url}: captcha")


async def _read_url_snapshot(page: Page) -> tuple[str, str] | None:
    url = page.url
    html = await page.content()
    return (url, html) if page.url == url else None


async def wait_for_settled_snapshot(
    documents: PageDocuments,
    deadline: float | None,
    *,
    challenge_checker: Callable[[str], bool] = is_fetch_challenge,
    read_snapshot: _SnapshotReader = _read_url_snapshot,
    collect_links: Callable[[], Awaitable[None]] | None = None,
) -> tuple[str, str]:
    page = documents.page
    interstitial_deadline: float | None = None
    remaining_steps = iter(_SCROLL_STEPS)
    while True:
        check_deadline(deadline)
        loaded = await _wait_for_stage(
            page, "load", PAGE_LOAD_WAIT_SEC, challenge_checker, read_snapshot
        )
        idle = await _wait_for_stage(
            page, "networkidle", NETWORKIDLE_WAIT_SEC, challenge_checker, read_snapshot
        )
        try:
            if loaded.saw_interstitial or idle.saw_interstitial:
                raise _AkamaiInterstitial
            if idle.snapshot is None:
                raise idle.last_read_error or TimeoutError()
            with documents.scrolling():
                await scroll_page(
                    documents, deadline, steps=remaining_steps, collect_links=collect_links
                )
                check_deadline(deadline)
                snapshot = await documents.read(read_snapshot, page)
                if snapshot is None:
                    check_deadline(deadline)
                    snapshot = await documents.read(read_snapshot, page)
            if snapshot is None:
                raise RuntimeError("URL changed while reading the page")
            check_challenge(*snapshot, challenge_checker)
            return snapshot
        except _AkamaiInterstitial:
            if interstitial_deadline is None:
                interstitial_deadline = time.monotonic() + INTERSTITIAL_WAIT_SEC
            await _wait_for_interstitial_to_clear(page, interstitial_deadline, read_snapshot)


async def _wait_for_interstitial_to_clear(
    page: Page, deadline: float, read_snapshot: _SnapshotReader
) -> None:
    read: asyncio.Task[tuple[str, str] | None] | None = None
    try:
        while (now := time.monotonic()) < deadline:
            read = asyncio.create_task(_read_before_deadline(page, read_snapshot, deadline))
            done, _ = await asyncio.wait({read}, timeout=deadline - now)
            if not done:
                break
            try:
                snapshot = read.result()
            except PAGE_OPERATION_ERRORS as exc:
                if is_browser_disconnect_error(exc):
                    raise
                snapshot = None
            if snapshot is not None and not is_akamai_challenge(snapshot[1]):
                return
            remaining_sec = deadline - time.monotonic()
            await asyncio.sleep(max(0.0, min(CHALLENGE_POLL_INTERVAL_SEC, remaining_sec)))
    finally:
        if read is not None:
            read.cancel()
            await asyncio.gather(read, return_exceptions=True)
    raise PageChallenge(f"{page.url}: captcha")


async def _wait_for_stage(
    page: Page,
    state: Literal["load", "networkidle"],
    timeout_sec: float,
    challenge_checker: Callable[[str], bool],
    read_snapshot: _SnapshotReader,
) -> _StageResult:
    started_at = time.monotonic()
    deadline = started_at + timeout_sec
    next_tick = started_at
    latest_tick = -1.0
    result = _StageResult(snapshot=None)
    previous_clear_snapshot: tuple[str, str] | None = None
    pending: dict[asyncio.Task[Any], float] = {}
    final_read: asyncio.Task[Any] | None = None
    wait_task = asyncio.create_task(
        page.wait_for_load_state(state, timeout=int(timeout_sec * 1000))
    )

    try:
        while (now := time.monotonic()) < deadline:
            if wait_task.done() and final_read is None:
                error = wait_task.exception()
                if error is not None and not is_timeout_error(error):
                    raise error
                final_read = asyncio.create_task(
                    _read_before_deadline(page, read_snapshot, deadline)
                )
                pending[final_read] = now
            elif now >= next_tick:
                pending[
                    asyncio.create_task(_read_before_deadline(page, read_snapshot, deadline))
                ] = next_tick

            tick = int((now - started_at) / CHALLENGE_POLL_INTERVAL_SEC) + 1
            next_tick = started_at + tick * CHALLENGE_POLL_INTERVAL_SEC
            waiting = set(pending)
            if final_read is None:
                waiting.add(wait_task)
            done, _ = await asyncio.wait(
                waiting,
                timeout=min(next_tick, deadline) - now,
                return_when=asyncio.FIRST_COMPLETED,
            )
            done.discard(wait_task)
            for read in sorted(done, key=pending.__getitem__, reverse=True):
                read_tick = pending.pop(read)
                try:
                    snapshot = read.result()
                except PAGE_OPERATION_ERRORS as exc:
                    if is_browser_disconnect_error(exc):
                        raise
                    if result.snapshot is None:
                        result = _StageResult(snapshot=None, last_read_error=exc)
                    continue
                if snapshot is None or read_tick <= latest_tick or time.monotonic() >= deadline:
                    continue
                latest_tick = read_tick
                is_interstitial = is_akamai_challenge(snapshot[1])
                can_reuse_check = (
                    challenge_checker is is_fetch_challenge and snapshot == previous_clear_snapshot
                )
                is_challenge = (
                    not is_interstitial and not can_reuse_check and challenge_checker(snapshot[1])
                )
                if time.monotonic() >= deadline:
                    break
                if is_challenge:
                    raise PageChallenge(f"{snapshot[0]}: captcha")
                previous_clear_snapshot = None if is_interstitial else snapshot
                result = _StageResult(
                    snapshot=snapshot,
                    saw_interstitial=result.saw_interstitial or is_interstitial,
                )
            if final_read in done:
                break
    finally:
        wait_task.cancel()
        for read in pending:
            read.cancel()
        await asyncio.gather(wait_task, *pending, return_exceptions=True)

    return result


async def _read_before_deadline(
    page: Page, read_snapshot: _SnapshotReader, deadline: float
) -> tuple[str, str] | None:
    if time.monotonic() >= deadline:
        return None
    return await read_snapshot(page)


async def scroll_page(
    documents: PageDocuments,
    deadline: float | None,
    *,
    steps: Iterable[int] = _SCROLL_STEPS,
    collect_links: Callable[[], Awaitable[None]] | None = None,
) -> None:
    page = documents.page

    async def collect_and_measure(expression: str) -> Any:
        if collect_links is not None:
            await collect_links()
        return await page.evaluate(expression)

    check_deadline(deadline)
    last_height = await documents.read(collect_and_measure, _SCROLL_HEIGHT)
    stable_at_bottom = 0
    for _ in steps:
        check_deadline(deadline)
        await retry_on_navigation(page.evaluate, "window.scrollBy(0, window.innerHeight)")
        await wait_for_scroll(page, last_height, deadline)
        height, bottom = await documents.read(
            collect_and_measure,
            """() => [document.documentElement?.scrollHeight,
                document.documentElement !== null &&
                window.scrollY + window.innerHeight >= document.documentElement.scrollHeight]""",
        )
        stable_at_bottom = stable_at_bottom + 1 if bottom and height == last_height else 0
        last_height = height
        if stable_at_bottom >= 2:
            break


async def wait_for_scroll(page: Page, last_height: int | None, deadline: float | None) -> None:
    with anyio.move_on_after(SCROLL_MAX_WAIT_SEC) as wait:
        stable_since = anyio.current_time()
        is_idle = False
        while True:
            check_deadline(deadline)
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
                    await page.wait_for_load_state("networkidle", timeout=interval * 1000)
                    is_idle = True
                except PlaywrightTimeoutError:
                    pass

            height = await retry_on_navigation(page.evaluate, _SCROLL_HEIGHT)
            if height != last_height:
                last_height = height
                is_idle = False
                if height is not None:
                    stable_since = anyio.current_time()
