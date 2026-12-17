import asyncio
import re
import sys
import time
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Any, Literal

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from stealthweb.browser.session import (
    PAGE_OPERATION_ERRORS,
    BrowserClient,
    BrowserConnectionError,
    BrowserLaunchError,
    close_context_safely,
    is_browser_disconnect_error,
)
from stealthweb.detect import is_search_challenge
from stealthweb.engines.common import (
    DEFAULT_RESULT_LIMIT,
    EngineName,
    SearchHtml,
    SearchResult,
    deduplicate_and_limit,
)
from stealthweb.engines.registry import ENGINE_ORDER, EngineSpec, ResolveUrls, get_engine
from stealthweb.signals import DeadlineExceededError, check_deadline

PAGE_OPEN_TIMEOUT_MS = 30_000
RESULT_WAIT_TIMEOUT_SEC = 10.0
RESULT_POLL_INTERVAL_SEC = 0.25

_MS_PER_SEC = 1000.0
_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\u2028\u2029]")
_MARKDOWN_ESCAPE_RE = re.compile(r"([`*_[\]])")
_MARKDOWN_ANGLE_URL_RE = re.compile(r"[()\s]")


class _EngineError(Exception):
    pass


@dataclass(frozen=True)
class SearchFailure:
    engine: EngineName
    reason: str


@dataclass(frozen=True)
class SearchResponse:
    query: str
    engines: list[EngineName]
    took_ms: int
    results: list[SearchResult]
    errors: list[SearchFailure]


class SearchFailedError(Exception):
    def __init__(self, failures: Sequence[SearchFailure]) -> None:
        self.failures = list(failures)
        detail = "; ".join(f"{item.engine}: {item.reason}" for item in self.failures)
        super().__init__(f"Search failed: {detail}")


@dataclass(frozen=True)
class _AttemptSuccess:
    kind: Literal["success"]
    results: list[SearchResult]


@dataclass(frozen=True)
class _AttemptFailure:
    kind: Literal["failure"]
    reason: str
    retryable: bool
    disconnected: bool = False


_AttemptOutcome = _AttemptSuccess | _AttemptFailure


def format_search_markdown(response: SearchResponse) -> str:
    lines = [f"# {_single_line(response.query)} ({', '.join(response.engines)})", ""]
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
        "engines": response.engines,
        "tookMs": response.took_ms,
        "results": [_serialize_result(item) for item in response.results],
    }
    if response.errors:
        payload["errors"] = [
            {"engine": item.engine, "reason": item.reason} for item in response.errors
        ]
    return payload


async def execute_search(
    session: BrowserClient | Any,
    query: str,
    *,
    lang: str | None = None,
    challenge_checker: Callable[[EngineName, str, str], bool] | None = None,
    deadline: float | None = None,
) -> SearchResponse:
    checker = challenge_checker if challenge_checker is not None else is_search_challenge
    check_deadline(deadline)
    await session.ensure_started()

    started_at = time.monotonic()
    urls: dict[EngineName, str] = {}
    outcomes: dict[EngineName, _AttemptOutcome] = {}
    for name in ENGINE_ORDER:
        check_deadline(deadline)
        try:
            urls[name] = _call_engine(get_engine(name).build_url, query, lang)
        except _EngineError as exc:
            outcomes[name] = _AttemptFailure(kind="failure", reason=str(exc), retryable=False)

    outcomes.update(await _search_batch(session, urls, checker, deadline, attempt=1))
    disconnected = {
        name: urls[name]
        for name, outcome in outcomes.items()
        if outcome.kind == "failure" and outcome.disconnected and outcome.retryable
    }
    check_deadline(deadline)
    if disconnected:
        try:
            await session.restart()
        except (BrowserConnectionError, BrowserLaunchError, *PAGE_OPERATION_ERRORS) as exc:
            failure = _AttemptFailure(
                kind="failure", reason=_restart_failure_reason(exc), retryable=False
            )
            outcomes.update(dict.fromkeys(disconnected, failure))
        else:
            outcomes.update(
                await _search_batch(session, disconnected, checker, deadline, attempt=2)
            )

    check_deadline(deadline)
    successes: dict[EngineName, list[SearchResult]] = {}
    errors: list[SearchFailure] = []
    for name in ENGINE_ORDER:
        outcome = outcomes[name]
        if outcome.kind == "success":
            successes[name] = outcome.results
        else:
            errors.append(SearchFailure(name, outcome.reason))
    if not successes:
        raise SearchFailedError(errors)

    results = _merge_results(successes)
    check_deadline(deadline)
    return SearchResponse(query, list(successes), _elapsed_ms(started_at), results, errors)


async def _search_batch(
    session: BrowserClient | Any,
    urls: dict[EngineName, str],
    checker: Callable[[EngineName, str, str], bool],
    deadline: float | None,
    *,
    attempt: int,
) -> dict[EngineName, _AttemptOutcome]:
    browser = session.browser

    async def search_engine(name: EngineName, url: str) -> _AttemptOutcome:
        check_deadline(deadline)
        engine = get_engine(name)
        outcome = await _run_search_attempt(browser, engine, url, checker)
        check_deadline(deadline)
        if (
            attempt == 2
            or outcome.kind == "success"
            or not outcome.retryable
            or outcome.disconnected
        ):
            return outcome

        retry = await _run_search_attempt(browser, engine, url, checker)
        check_deadline(deadline)
        if retry.kind == "failure":
            return replace(retry, retryable=False)
        return retry

    try:
        async with asyncio.TaskGroup() as group:
            tasks = {
                name: group.create_task(search_engine(name, url)) for name, url in urls.items()
            }
    except* DeadlineExceededError:
        raise DeadlineExceededError() from None
    return {name: task.result() for name, task in tasks.items()}


def _restart_failure_reason(exc: Exception) -> str:
    cause: BaseException | None = exc
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        if _is_timeout_error(cause):
            return "timeout"
        seen.add(id(cause))
        cause = cause.__cause__ or cause.__context__
    if isinstance(exc, BrowserConnectionError) and (
        str(exc) == "timeout" or str(exc).startswith("error: ")
    ):
        return _single_line(str(exc))
    return _error_reason(exc)


def _merge_results(successes: dict[EngineName, list[SearchResult]]) -> list[SearchResult]:
    by_url: dict[str, dict[EngineName, SearchResult]] = {}
    for name, results in successes.items():
        for result in results:
            by_url.setdefault(result.url, {})[name] = result

    def sort_key(hits: dict[EngineName, SearchResult]) -> tuple[Fraction, int, int]:
        representative = next(iter(hits))
        score = sum((Fraction(1, hit.rank) for hit in hits.values()), Fraction()) * len(hits)
        return -score, hits[representative].rank, ENGINE_ORDER.index(representative)

    ranked = sorted(by_url.values(), key=sort_key)[:DEFAULT_RESULT_LIMIT]
    return [
        replace(next(iter(hits.values())), rank=rank, engines=tuple(hits))
        for rank, hits in enumerate(ranked, start=1)
    ]


def _call_engine[T, **P](operation: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    try:
        return operation(*args, **kwargs)
    except Exception as exc:
        raise _EngineError(_error_reason(exc)) from exc


async def _run_search_attempt(
    browser: Any,
    engine: EngineSpec,
    search_url: str,
    challenge_checker: Callable[[EngineName, str, str], bool],
) -> _AttemptOutcome:
    context: Any = None
    try:
        try:
            context = await browser.new_context()
            page = await context.new_page()
            await page.goto(search_url, wait_until="domcontentloaded", timeout=PAGE_OPEN_TIMEOUT_MS)
        except PAGE_OPERATION_ERRORS as exc:
            return _open_failure(exc)

        outcome = await _wait_for_results(
            page=page,
            engine=engine,
            challenge_checker=challenge_checker,
        )
        if outcome.kind != "success" or engine.resolve_urls is None:
            return outcome
        return await _resolve_result_urls(context, engine.resolve_urls, outcome)
    finally:
        if context is not None:
            await close_context_safely(context)


async def _resolve_result_urls(
    context: Any,
    resolve_urls: ResolveUrls,
    success: _AttemptSuccess,
) -> _AttemptOutcome:
    resolution = await resolve_urls(context, success.results)
    if resolution.warning is not None:
        message = _single_line(resolution.warning)
        print(f"Warning: failed to resolve result URLs: {message}", file=sys.stderr)

    resolved = deduplicate_and_limit(resolution.results)
    if not resolved:
        return _AttemptFailure(kind="failure", reason="no results", retryable=False)
    return _AttemptSuccess(kind="success", results=resolved)


def _elapsed_ms(started_at: float) -> int:
    return max(0, round((time.monotonic() - started_at) * _MS_PER_SEC))


async def _wait_for_results(
    *,
    page: Any,
    engine: EngineSpec,
    challenge_checker: Callable[[EngineName, str, str], bool],
) -> _AttemptOutcome:
    poll_start = time.monotonic()
    deadline = poll_start + RESULT_WAIT_TIMEOUT_SEC
    latest: tuple[str, SearchHtml] | Exception | None = None
    async with aclosing(_poll_snapshots(page, poll_start, deadline)) as snapshots:
        async for snapshot in snapshots:
            if isinstance(snapshot, Exception):
                latest = snapshot
                if is_browser_disconnect_error(snapshot):
                    return _open_failure(snapshot)
                continue

            url, source = snapshot
            html = SearchHtml(source)
            latest = url, html
            if challenge_checker is is_search_challenge:
                challenged = is_search_challenge(engine.name, url, html)
            else:
                challenged = challenge_checker(engine.name, url, source)
            if challenged:
                return _AttemptFailure(kind="failure", reason="captcha", retryable=True)
            if _has_ready_element(html, engine.ready_selectors):
                return _parse_snapshot(engine, url, html)

    if latest is None:
        return _AttemptFailure(kind="failure", reason="timeout", retryable=False)
    if isinstance(latest, Exception):
        reason = "timeout" if _is_timeout_error(latest) else _error_reason(latest)
        return _AttemptFailure(kind="failure", reason=reason, retryable=False)
    return _parse_snapshot(engine, *latest)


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
    html: SearchHtml,
) -> _AttemptOutcome:
    try:
        parsed = _call_engine(engine.parse_snapshot, html, page_url)
    except _EngineError as exc:
        return _AttemptFailure(kind="failure", reason=str(exc), retryable=False)

    if engine.resolve_urls is None:
        parsed = deduplicate_and_limit(parsed)
    else:
        parsed = parsed[:DEFAULT_RESULT_LIMIT]

    if not parsed:
        return _AttemptFailure(kind="failure", reason="no results", retryable=False)

    return _AttemptSuccess(kind="success", results=parsed)


def _has_ready_element(html: SearchHtml, selectors: tuple[str, ...]) -> bool:
    return any(html.soup.select_one(selector) is not None for selector in selectors)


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
    entry["url"] = result.url
    if display_url := result.display_url:
        entry["display_url"] = display_url
    if result.type:
        entry["type"] = result.type
    if result.snippet:
        entry["snippet"] = result.snippet
    entry["engines"] = list(result.engines)
    return entry


def _single_line(text: str) -> str:
    return _LINE_BREAK_RE.sub(" ", text)


def _escape_markdown(text: str) -> str:
    return _MARKDOWN_ESCAPE_RE.sub(r"\\\1", _single_line(text))
