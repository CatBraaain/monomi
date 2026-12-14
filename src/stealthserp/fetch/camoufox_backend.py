import asyncio
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

import trafilatura
from playwright._impl._errors import TargetClosedError
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from stealthserp.browser.camoufox import PAGE_OPEN_TIMEOUT_SEC
from stealthserp.browser.session import (
    BrowserDisconnectedError,
    BrowserLaunchError,
    BrowserSession,
    is_browser_disconnect_error,
)
from stealthserp.detect import is_fetch_challenge
from stealthserp.fetch.format import format_camoufox_markdown
from stealthserp.fetch.types import BackendFailedError, BackendOutcome, format_error_reason
from stealthserp.signals import DeadlineExceededError, check_deadline, current_deadline

PAGE_OPEN_TIMEOUT_MS = int(PAGE_OPEN_TIMEOUT_SEC * 1000)
PAGE_LOAD_WAIT_SEC = 5.0
NETWORKIDLE_WAIT_SEC = 5.0
CHALLENGE_POLL_INTERVAL_SEC = 0.25

_MS_PER_SEC = 1000.0
_MAX_ATTEMPTS = 2
_HTTP_ERROR_MIN = 400
_HTTP_ERROR_MAX = 599
_CONTEXT_CLOSE_TIMEOUT_SEC = 5.0
_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\u2028\u2029]")

_PAGE_OPERATION_ERRORS = (
    PlaywrightError,
    TargetClosedError,
    BrowserDisconnectedError,
    TimeoutError,
    OSError,
    EOFError,
    RuntimeError,
    ValueError,
    asyncio.InvalidStateError,
)
_EXTRACT_ERRORS = (
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    AttributeError,
    RuntimeError,
    LookupError,
    SyntaxError,
    OSError,
)


@dataclass(frozen=True, kw_only=True)
class CamoufoxOutcome(BackendOutcome):
    attempt_started_at: float


@dataclass(frozen=True)
class _CamoufoxSuccess:
    kind: Literal["success"]
    url: str
    markdown: str


@dataclass(frozen=True)
class _CamoufoxFailure:
    kind: Literal["failure"]
    reason: str
    retryable: bool
    disconnected: bool = False


_AttemptOutcome = _CamoufoxSuccess | _CamoufoxFailure


@dataclass(frozen=True)
class _StageResult:
    snapshot: tuple[str, str] | None
    failure: _CamoufoxFailure | None = None
    last_read_error: Exception | None = None


def extract_html_markdown(html: str, url: str) -> tuple[str | None, str | None]:
    metadata = trafilatura.extract_metadata(html, default_url=url)
    raw_title = metadata.title if metadata is not None else None
    clean_title = _single_line(raw_title).strip() if raw_title else ""

    extracted_body = trafilatura.extract(
        html,
        url=url,
        output_format="markdown",
        with_metadata=False,
    )
    clean_body = extracted_body.strip() if extracted_body else ""

    return (clean_title or None), (clean_body or None)


async def fetch_via_camoufox(
    session: BrowserSession | Any,
    url: str,
    *,
    challenge_checker: Callable[[str], bool] | None = None,
    extractor: Callable[[str, str], tuple[str | None, str | None]] | None = None,
) -> BackendOutcome:
    checker = challenge_checker if challenge_checker is not None else is_fetch_challenge
    extract_fn = extractor if extractor is not None else extract_html_markdown
    stage_failures: list[str] = []
    needs_restart = False

    for attempt_index in range(_MAX_ATTEMPTS):
        check_deadline(current_deadline.get())
        if needs_restart:
            await session.restart()
            needs_restart = False
        else:
            await session.ensure_started()

        attempt_started_at = time.monotonic()
        outcome = await _run_camoufox_attempt(session, url, checker, extract_fn)
        if outcome.kind == "success":
            return CamoufoxOutcome(
                attempt_started_at=attempt_started_at,
                body=outcome.markdown,
                url=outcome.url,
                stage_failures=tuple(stage_failures),
            )

        stage_failures.append(outcome.reason)
        needs_restart = outcome.disconnected
        is_last_attempt = attempt_index + 1 >= _MAX_ATTEMPTS
        if not outcome.retryable or is_last_attempt:
            raise BackendFailedError(outcome.reason, stage_failures=tuple(stage_failures))

    raise BackendFailedError(
        "error: camoufox exhausted attempts", stage_failures=tuple(stage_failures)
    )


async def _run_camoufox_attempt(
    session: BrowserSession | Any,
    url: str,
    challenge_checker: Callable[[str], bool],
    extractor: Callable[[str, str], tuple[str | None, str | None]],
) -> _AttemptOutcome:
    context: Any = None
    try:
        try:
            open_deadline = asyncio.get_running_loop().time() + PAGE_OPEN_TIMEOUT_MS / _MS_PER_SEC
            async with asyncio.timeout_at(open_deadline):
                context = await session.new_context()
                page = await context.new_page()
                response = await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=PAGE_OPEN_TIMEOUT_MS,
                )
            if asyncio.get_running_loop().time() >= open_deadline:
                raise TimeoutError
        except (BrowserLaunchError, DeadlineExceededError):
            raise
        except _PAGE_OPERATION_ERRORS as exc:
            return _open_failure(exc)

        status_code = response.status if response is not None else None
        if status_code is not None and _HTTP_ERROR_MIN <= status_code <= _HTTP_ERROR_MAX:
            return _CamoufoxFailure(kind="failure", reason=f"http {status_code}", retryable=False)

        return await _wait_and_extract(page, challenge_checker, extractor)
    finally:
        if context is not None:
            await _close_context_safely(context)


async def _wait_and_extract(
    page: Any,
    challenge_checker: Callable[[str], bool],
    extractor: Callable[[str, str], tuple[str | None, str | None]],
) -> _AttemptOutcome:
    loaded = await _wait_for_stage(page, "load", PAGE_LOAD_WAIT_SEC, challenge_checker)
    if loaded.failure is not None:
        return loaded.failure
    idle = await _wait_for_stage(page, "networkidle", NETWORKIDLE_WAIT_SEC, challenge_checker)
    if idle.failure is not None:
        return idle.failure
    if idle.snapshot is None:
        return _open_failure(idle.last_read_error or TimeoutError())

    final_url, final_html = idle.snapshot
    try:
        title, body = extractor(final_html, final_url)
    except _EXTRACT_ERRORS as exc:
        return _CamoufoxFailure(
            kind="failure",
            reason=format_error_reason(exc),
            retryable=False,
        )

    if not body:
        return _CamoufoxFailure(kind="failure", reason="no content", retryable=False)

    markdown = format_camoufox_markdown(final_url, body, title)
    return _CamoufoxSuccess(kind="success", url=final_url, markdown=markdown)


async def _wait_for_stage(
    page: Any,
    state: Literal["load", "networkidle"],
    timeout_sec: float,
    challenge_checker: Callable[[str], bool],
) -> _StageResult:
    started_at = time.monotonic()
    deadline = started_at + timeout_sec
    next_tick = started_at
    latest_tick = -1.0
    result = _StageResult(snapshot=None)
    pending: dict[asyncio.Task[Any], float] = {}
    final_read: asyncio.Task[Any] | None = None
    wait_task = asyncio.create_task(
        page.wait_for_load_state(state, timeout=int(timeout_sec * _MS_PER_SEC))
    )

    try:
        while (now := time.monotonic()) < deadline:
            if wait_task.done() and final_read is None:
                error = wait_task.exception()
                if error is not None and not _is_timeout_error(error):
                    return _StageResult(snapshot=None, failure=_open_failure(error))
                final_read = asyncio.create_task(_read_snapshot(page, deadline))
                pending[final_read] = now
            elif now >= next_tick:
                pending[asyncio.create_task(_read_snapshot(page, deadline))] = next_tick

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
                except _PAGE_OPERATION_ERRORS as exc:
                    if is_browser_disconnect_error(exc):
                        return _StageResult(snapshot=None, failure=_open_failure(exc))
                    if result.snapshot is None:
                        result = _StageResult(snapshot=None, last_read_error=exc)
                    continue
                if snapshot is None or read_tick <= latest_tick or time.monotonic() >= deadline:
                    continue
                latest_tick = read_tick
                is_challenge = challenge_checker(snapshot[1])
                if time.monotonic() >= deadline:
                    break
                if is_challenge:
                    failure = _CamoufoxFailure(kind="failure", reason="captcha", retryable=True)
                    return _StageResult(snapshot=None, failure=failure)
                result = _StageResult(snapshot=snapshot)
            if final_read in done:
                break
    finally:
        wait_task.cancel()
        for read in pending:
            read.cancel()
        await asyncio.gather(wait_task, *pending, return_exceptions=True)

    return result


async def _read_snapshot(page: Any, deadline: float) -> tuple[str, str] | None:
    if time.monotonic() >= deadline:
        return None
    url = page.url
    html = await page.content()
    return (url, html) if page.url == url else None


async def _close_context_safely(context: Any) -> None:
    try:
        await asyncio.wait_for(context.close(), timeout=_CONTEXT_CLOSE_TIMEOUT_SEC)
    except _PAGE_OPERATION_ERRORS as exc:
        if not is_browser_disconnect_error(exc):
            print(
                f"Warning: failed to close browser context: {_single_line(str(exc))}",
                file=sys.stderr,
            )


def _open_failure(exc: BaseException) -> _CamoufoxFailure:
    if _is_timeout_error(exc):
        return _CamoufoxFailure(kind="failure", reason="timeout", retryable=True)
    return _CamoufoxFailure(
        kind="failure",
        reason=format_error_reason(exc),
        retryable=True,
        disconnected=is_browser_disconnect_error(exc),
    )


def _is_timeout_error(exc: BaseException) -> bool:
    return isinstance(exc, (TimeoutError, PlaywrightTimeoutError)) or (
        type(exc).__name__ == "TimeoutError"
    )


def _single_line(text: str) -> str:
    return _LINE_BREAK_RE.sub(" ", text)
