import asyncio
import re
import sys
import time
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any, Literal

from bs4 import BeautifulSoup
from playwright._impl._errors import TargetClosedError
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from stealthserp.browser.session import (
    BrowserDisconnectedError,
    BrowserLaunchError,
    BrowserSession,
    is_browser_disconnect_error,
)
from stealthserp.detect import is_search_challenge
from stealthserp.engines.common import (
    DEFAULT_RESULT_LIMIT,
    EngineName,
    SearchResult,
    deduplicate_and_limit,
)
from stealthserp.engines.registry import ENGINE_ORDER, EngineSpec, ResolveUrls, get_engine
from stealthserp.signals import check_deadline

PAGE_OPEN_TIMEOUT_MS = 30_000
RESULT_WAIT_TIMEOUT_SEC = 5.0
RESULT_POLL_INTERVAL_SEC = 0.25

_MS_PER_SEC = 1000.0
_MAX_ATTEMPTS_PER_ENGINE = 2
_CONTEXT_CLOSE_TIMEOUT_SEC = 5.0
_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\u2028\u2029]")
_MARKDOWN_ESCAPE_RE = re.compile(r"([`*_[\]])")
_MARKDOWN_ANGLE_URL_RE = re.compile(r"[()\s]")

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


class _EngineError(Exception):
    pass


@dataclass(frozen=True)
class SearchFallback:
    engine: EngineName
    reason: str


@dataclass(frozen=True)
class SearchResponse:
    query: str
    engine: EngineName
    took_ms: int
    results: list[SearchResult]
    fallbacks: list[SearchFallback]


class SearchFailedError(Exception):
    def __init__(self, failures: Sequence[SearchFallback]) -> None:
        self.failures = list(failures)
        detail = "; ".join(f"{item.engine}: {item.reason}" for item in self.failures)
        super().__init__(f"Search failed: {detail}")


@dataclass(frozen=True)
class _AttemptSuccess:
    kind: Literal["success"]
    results: list[SearchResult]
    took_ms: int


@dataclass(frozen=True)
class _AttemptFailure:
    kind: Literal["failure"]
    reason: str
    retryable: bool
    disconnected: bool = False


_AttemptOutcome = _AttemptSuccess | _AttemptFailure


def format_search_markdown(response: SearchResponse) -> str:
    lines = [f"# {_single_line(response.query)} ({response.engine})", ""]
    for item in response.results:
        link_text = _escape_markdown(item.title if item.title else item.url)
        destination = f"<{item.url}>" if _MARKDOWN_ANGLE_URL_RE.search(item.url) else item.url
        lines.append(f"{item.rank}. [{link_text}]({destination})")
        if item.snippet:
            lines.append(f"   {_escape_markdown(item.snippet)}")
    return "\n".join(lines) + "\n"


def format_search_json(response: SearchResponse) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "query": response.query,
        "engine": response.engine,
        "tookMs": response.took_ms,
        "results": [_serialize_result(item) for item in response.results],
    }
    if response.fallbacks:
        payload["fallbacks"] = [
            {"engine": item.engine, "reason": item.reason} for item in response.fallbacks
        ]
    return payload


async def execute_search(
    session: BrowserSession | Any,
    query: str,
    *,
    lang: str | None = None,
    engine: EngineName | None = None,
    challenge_checker: Callable[[EngineName, str, str], bool] | None = None,
    deadline: float | None = None,
) -> SearchResponse:
    checker = challenge_checker if challenge_checker is not None else is_search_challenge
    engine_names: tuple[EngineName, ...] = (engine,) if engine is not None else ENGINE_ORDER
    fallbacks: list[SearchFallback] = []
    last_failures: list[SearchFallback] = []
    needs_restart = False
    check_deadline(deadline)
    await session.ensure_started()

    for engine_name in engine_names:
        check_deadline(deadline)
        engine_spec = get_engine(engine_name)
        try:
            search_url = _call_engine(engine_spec.build_url, query, lang)
        except _EngineError as exc:
            failure = SearchFallback(engine=engine_name, reason=str(exc))
            fallbacks.append(failure)
            last_failures.append(failure)
            continue

        last_failure: _AttemptFailure | None = None
        for _ in range(_MAX_ATTEMPTS_PER_ENGINE):
            check_deadline(deadline)
            if needs_restart:
                await session.restart()
                needs_restart = False

            outcome = await _run_search_attempt(session, engine_spec, search_url, checker)
            if outcome.kind == "success":
                return SearchResponse(
                    query=query,
                    engine=engine_name,
                    took_ms=outcome.took_ms,
                    results=outcome.results,
                    fallbacks=fallbacks,
                )

            fallbacks.append(SearchFallback(engine=engine_name, reason=outcome.reason))
            needs_restart = outcome.disconnected
            last_failure = outcome
            if not outcome.retryable:
                break

        if last_failure is not None:
            last_failures.append(SearchFallback(engine=engine_name, reason=last_failure.reason))

    raise SearchFailedError(last_failures)


def _call_engine[T, **P](operation: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    try:
        return operation(*args, **kwargs)
    except Exception as exc:
        raise _EngineError(_error_reason(exc)) from exc


async def _run_search_attempt(
    session: BrowserSession | Any,
    engine: EngineSpec,
    search_url: str,
    challenge_checker: Callable[[EngineName, str, str], bool],
) -> _AttemptOutcome:
    context: Any = None
    try:
        try:
            context = await session.new_context()
            page = await context.new_page()
            attempt_started_at = time.monotonic()
            await page.goto(search_url, wait_until="domcontentloaded", timeout=PAGE_OPEN_TIMEOUT_MS)
        except BrowserLaunchError:
            raise
        except _PAGE_OPERATION_ERRORS as exc:
            return _open_failure(exc)

        outcome = await _wait_for_results(
            page=page,
            engine=engine,
            started_at=attempt_started_at,
            challenge_checker=challenge_checker,
        )
        if outcome.kind != "success" or engine.resolve_urls is None:
            return outcome
        return await _resolve_result_urls(
            context, engine.resolve_urls, outcome, started_at=attempt_started_at
        )
    finally:
        if context is not None:
            await _close_context_safely(context)


async def _resolve_result_urls(
    context: Any,
    resolve_urls: ResolveUrls,
    success: _AttemptSuccess,
    *,
    started_at: float,
) -> _AttemptOutcome:
    resolution = await resolve_urls(context, success.results)
    if resolution.warning is not None:
        message = _single_line(resolution.warning)
        print(f"Warning: failed to resolve result URLs: {message}", file=sys.stderr)

    resolved = deduplicate_and_limit(resolution.results)
    if not resolved:
        return _AttemptFailure(kind="failure", reason="no results", retryable=False)
    return _AttemptSuccess(kind="success", results=resolved, took_ms=_elapsed_ms(started_at))


def _elapsed_ms(started_at: float) -> int:
    return max(0, round((time.monotonic() - started_at) * _MS_PER_SEC))


async def _wait_for_results(
    *,
    page: Any,
    engine: EngineSpec,
    started_at: float,
    challenge_checker: Callable[[EngineName, str, str], bool],
) -> _AttemptOutcome:
    poll_start = time.monotonic()
    deadline = poll_start + RESULT_WAIT_TIMEOUT_SEC
    latest: tuple[str, str] | Exception | None = None
    async with aclosing(_poll_snapshots(page, poll_start, deadline)) as snapshots:
        async for snapshot in snapshots:
            latest = snapshot
            if isinstance(snapshot, Exception):
                if is_browser_disconnect_error(snapshot):
                    return _AttemptFailure(
                        kind="failure",
                        reason=_error_reason(snapshot),
                        retryable=False,
                        disconnected=True,
                    )
                continue

            url, html = snapshot
            if challenge_checker(engine.name, url, html):
                return _AttemptFailure(kind="failure", reason="captcha", retryable=True)
            if _has_ready_element(html, engine.ready_selectors):
                return _parse_snapshot(engine, url, html, started_at)

    if latest is None:
        return _AttemptFailure(kind="failure", reason="timeout", retryable=False)
    if isinstance(latest, Exception):
        reason = "timeout" if _is_timeout_error(latest) else _error_reason(latest)
        return _AttemptFailure(kind="failure", reason=reason, retryable=False)
    return _parse_snapshot(engine, *latest, started_at)


async def _poll_snapshots(
    page: Any, poll_start: float, deadline: float
) -> AsyncGenerator[tuple[str, str] | Exception, None]:
    pending: dict[asyncio.Task[tuple[str, str] | None], int] = {}
    latest_tick = -1
    tick = 0
    try:
        while (now := time.monotonic()) < deadline:
            if now >= poll_start + tick * RESULT_POLL_INTERVAL_SEC:
                tick = max(tick, int((now - poll_start) / RESULT_POLL_INTERVAL_SEC))
                pending[asyncio.create_task(_read_snapshot(page, deadline))] = tick
                tick += 1

            next_tick = poll_start + tick * RESULT_POLL_INTERVAL_SEC
            delay = min(next_tick, deadline) - now
            if not pending:
                await asyncio.sleep(delay)
                continue
            done, _ = await asyncio.wait(
                pending, timeout=delay, return_when=asyncio.FIRST_COMPLETED
            )
            for read in sorted(done, key=pending.__getitem__, reverse=True):
                read_tick = pending.pop(read)
                error = read.exception()
                snapshot = error if isinstance(error, Exception) else read.result()
                if snapshot is None or read_tick <= latest_tick or time.monotonic() > deadline:
                    continue
                latest_tick = read_tick
                yield snapshot
    finally:
        for read in pending:
            read.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


async def _read_snapshot(page: Any, deadline: float) -> tuple[str, str] | None:
    if time.monotonic() >= deadline:
        return None
    url = page.url
    html = await page.content()
    return (url, html) if page.url == url else None


def _parse_snapshot(
    engine: EngineSpec,
    page_url: str,
    html: str,
    started_at: float,
) -> _AttemptOutcome:
    try:
        parsed = _call_engine(engine.parse_html, html, page_url)
    except _EngineError as exc:
        return _AttemptFailure(kind="failure", reason=str(exc), retryable=False)

    if engine.resolve_urls is None:
        parsed = deduplicate_and_limit(parsed)
    else:
        parsed = parsed[:DEFAULT_RESULT_LIMIT]

    if not parsed:
        return _AttemptFailure(kind="failure", reason="no results", retryable=False)

    took_ms = _elapsed_ms(started_at)
    return _AttemptSuccess(kind="success", results=parsed, took_ms=took_ms)


def _has_ready_element(html: str, selectors: tuple[str, ...]) -> bool:
    if not selectors:
        return False
    soup = BeautifulSoup(html, "html.parser")
    return any(soup.select_one(selector) is not None for selector in selectors)


async def _close_context_safely(context: Any) -> None:
    try:
        await asyncio.wait_for(context.close(), timeout=_CONTEXT_CLOSE_TIMEOUT_SEC)
    except _PAGE_OPERATION_ERRORS as exc:
        if not is_browser_disconnect_error(exc):
            print(
                f"Warning: failed to close browser context: {_single_line(str(exc))}",
                file=sys.stderr,
            )


def _open_failure(exc: Exception) -> _AttemptFailure:
    if _is_timeout_error(exc):
        return _AttemptFailure(kind="failure", reason="timeout", retryable=True)
    return _AttemptFailure(
        kind="failure",
        reason=_error_reason(exc),
        retryable=True,
        disconnected=is_browser_disconnect_error(exc),
    )


def _is_timeout_error(exc: BaseException) -> bool:
    return isinstance(exc, (TimeoutError, PlaywrightTimeoutError)) or (
        type(exc).__name__ == "TimeoutError"
    )


def _error_reason(exc: BaseException) -> str:
    message = _single_line(str(exc)).strip() or type(exc).__name__
    return f"error: {message}"


def _serialize_result(result: SearchResult) -> dict[str, Any]:
    entry: dict[str, Any] = {"rank": result.rank}
    if result.title:
        entry["title"] = result.title
    if result.url:
        entry["url"] = result.url
    if display_url := result.display_url:
        entry["display_url"] = display_url
    if result.type:
        entry["type"] = result.type
    if result.snippet:
        entry["snippet"] = result.snippet
    return entry


def _single_line(text: str) -> str:
    return _LINE_BREAK_RE.sub(" ", text)


def _escape_markdown(text: str) -> str:
    return _MARKDOWN_ESCAPE_RE.sub(r"\\\1", _single_line(text))
