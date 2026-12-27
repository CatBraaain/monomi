import asyncio
from collections import deque
from collections.abc import Awaitable, Callable

import anyio
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page, Response
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from monomi.signals import check_deadline

SCROLL_STEP_WAIT_SEC = 0.5
SCROLL_NETWORKIDLE_WAIT_SEC = 2.0
SCROLL_MAX_WAIT_SEC = 5.0
SCROLL_HEIGHT_POLL_SEC = 0.05


def watch_documents(page: Page) -> deque[tuple[str, Response]]:
    documents: deque[tuple[str, Response]] = deque()
    pending: Response | None = None

    def on_response(response: Response) -> None:
        nonlocal pending
        if response.request.is_navigation_request() and response.frame == page.main_frame:
            pending = response

    def on_navigation(frame: Frame) -> None:
        nonlocal pending
        if frame == page.main_frame and pending is not None:
            # HTTP redirects share one commit. Same-document changes have no response.
            documents.append((frame.url, pending))
            pending = None

    page.on("response", on_response)
    page.on("framenavigated", on_navigation)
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


async def scroll_page(
    page: Page,
    deadline: float | None,
    *,
    collect_links: Callable[[], Awaitable[None]] | None = None,
) -> None:
    check_deadline(deadline)
    if collect_links is not None:
        await collect_links()
    last_height = await retry_on_navigation(page.evaluate, "document.documentElement.scrollHeight")
    stable_at_bottom = 0
    for _ in range(20):
        check_deadline(deadline)
        await retry_on_navigation(page.evaluate, "window.scrollBy(0, window.innerHeight)")
        await wait_for_scroll(page, last_height, deadline)
        if collect_links is not None:
            await collect_links()
        height, bottom = await retry_on_navigation(
            page.evaluate,
            "() => [document.documentElement.scrollHeight, window.scrollY + window.innerHeight >= document.documentElement.scrollHeight]",
        )
        stable_at_bottom = stable_at_bottom + 1 if bottom and height == last_height else 0
        last_height = height
        if stable_at_bottom >= 2:
            break


async def wait_for_scroll(page: Page, last_height: int, deadline: float | None) -> None:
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

            height = await retry_on_navigation(
                page.evaluate, "document.documentElement.scrollHeight"
            )
            if height != last_height:
                last_height = height
                stable_since = anyio.current_time()
                is_idle = False
