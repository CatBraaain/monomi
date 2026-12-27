import asyncio
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

import trafilatura
from playwright.async_api import BrowserContext, StorageStateCookie

from monomi.browser.camoufox import PAGE_OPEN_TIMEOUT_SEC
from monomi.browser.render import (
    PageChallenge,
    is_timeout_error,
    wait_for_settled_snapshot,
    watch_documents,
)
from monomi.browser.session import (
    PAGE_OPERATION_ERRORS,
    BrowserClient,
    BrowserConnectionError,
    BrowserDisconnectedError,
    BrowserLaunchError,
    close_context_safely,
    is_browser_disconnect_error,
    protect_cookie_values,
    redact_browser_secrets,
)
from monomi.detect import is_fetch_challenge
from monomi.fetch.format import format_camoufox_markdown, format_error_reason
from monomi.fetch.types import BackendFailedError, BackendOutcome
from monomi.signals import DeadlineExceededError, check_deadline, current_deadline

PAGE_OPEN_TIMEOUT_MS = int(PAGE_OPEN_TIMEOUT_SEC * 1000)
_MS_PER_SEC = 1000.0
_MAX_ATTEMPTS = 2
_FIREFOX_MAX_COOKIE_AGE_SECONDS = 400 * 24 * 60 * 60
_HTTP_ERROR_MIN = 400
_HTTP_ERROR_MAX = 599
_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\u2028\u2029]")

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
    body: str


@dataclass(frozen=True)
class _CamoufoxFailure:
    kind: Literal["failure"]
    reason: str
    retryable: bool
    disconnected: bool = False


_AttemptOutcome = _CamoufoxSuccess | _CamoufoxFailure


def extract_html_markdown(html: str, url: str) -> tuple[str | None, str | None]:
    metadata = trafilatura.extract_metadata(html, default_url=url, extensive=False)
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
    session: BrowserClient | Any,
    url: str,
    *,
    cookies: list[StorageStateCookie] | None = None,
    html: bool = False,
    challenge_checker: Callable[[str], bool] | None = None,
    extractor: Callable[[str, str], tuple[str | None, str | None]] | None = None,
) -> BackendOutcome:
    checker = challenge_checker if challenge_checker is not None else is_fetch_challenge
    extract_fn = extractor if extractor is not None else extract_html_markdown
    stage_failures: list[str] = []
    needs_restart = False

    for attempt_index in range(_MAX_ATTEMPTS):
        check_deadline(current_deadline.get())
        try:
            if needs_restart:
                await session.restart()
            else:
                await session.ensure_started()

            attempt_started_at = time.monotonic()
            outcome = await _run_camoufox_attempt(session, url, cookies, checker, extract_fn, html)
        except BrowserConnectionError as exc:
            reason = redact_browser_secrets(str(exc))
            raise BackendFailedError(reason, stage_failures=(*stage_failures, reason)) from exc

        if outcome.kind == "success":
            return CamoufoxOutcome(
                attempt_started_at=attempt_started_at,
                body=outcome.body,
                url=outcome.url,
                stage_failures=tuple(stage_failures),
            )

        reason = outcome.reason
        if cookies and reason.startswith("error: "):
            with protect_cookie_values(cookies):
                reason = "error: " + redact_browser_secrets(reason.removeprefix("error: "))
        stage_failures.append(reason)
        needs_restart = outcome.disconnected
        is_last_attempt = attempt_index + 1 >= _MAX_ATTEMPTS
        if not outcome.retryable or is_last_attempt:
            raise BackendFailedError(reason, stage_failures=tuple(stage_failures))

    raise BackendFailedError(
        "error: camoufox exhausted attempts", stage_failures=tuple(stage_failures)
    )


async def _run_camoufox_attempt(
    session: BrowserClient | Any,
    url: str,
    cookies: list[StorageStateCookie] | None,
    challenge_checker: Callable[[str], bool],
    extractor: Callable[[str, str], tuple[str | None, str | None]],
    html: bool,
) -> _AttemptOutcome:
    context: Any = None
    try:
        try:
            open_deadline = asyncio.get_running_loop().time() + PAGE_OPEN_TIMEOUT_MS / _MS_PER_SEC
            async with asyncio.timeout_at(open_deadline):
                context = await session.new_context()
                if cookies:
                    await _apply_cookies(context, cookies)
                page = await context.new_page()
                documents = watch_documents(page)
                response = await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=PAGE_OPEN_TIMEOUT_MS,
                )
            if asyncio.get_running_loop().time() >= open_deadline:
                raise TimeoutError
        except (BrowserLaunchError, DeadlineExceededError):
            raise
        except PAGE_OPERATION_ERRORS as exc:
            return _open_failure(exc)

        status_code = response.status if response is not None else None
        if status_code is not None and _HTTP_ERROR_MIN <= status_code <= _HTTP_ERROR_MAX:
            return _CamoufoxFailure(kind="failure", reason=f"http {status_code}", retryable=False)

        try:
            settled = await wait_for_settled_snapshot(
                page, current_deadline.get(), challenge_checker=challenge_checker
            )
        except PageChallenge:
            settled = _CamoufoxFailure(kind="failure", reason="captcha", retryable=True)
        except PAGE_OPERATION_ERRORS as exc:
            settled = _open_failure(exc)
        for _, document in documents:
            if _HTTP_ERROR_MIN <= document.status <= _HTTP_ERROR_MAX:
                return _CamoufoxFailure(
                    kind="failure", reason=f"http {document.status}", retryable=False
                )
        if isinstance(settled, _CamoufoxFailure):
            return settled
        return _extract_snapshot(*settled, extractor, html)
    finally:
        if context is not None:
            await close_context_safely(context)


async def _apply_cookies(context: BrowserContext, cookies: list[StorageStateCookie]) -> None:
    latest_expiry = int(time.time()) + _FIREFOX_MAX_COOKIE_AGE_SECONDS
    try:
        await context.add_cookies(
            [
                {**cookie, "expires": min(cookie.get("expires", -1), latest_expiry)}
                for cookie in cookies
            ]
        )
    except Exception as exc:  # noqa: BLE001
        if is_timeout_error(exc):
            raise TimeoutError from None
        if is_browser_disconnect_error(exc):
            raise BrowserDisconnectedError("disconnected while applying cookies") from None
        raise BackendFailedError("error: could not apply cookies") from None


def _extract_snapshot(
    final_url: str,
    final_html: str,
    extractor: Callable[[str, str], tuple[str | None, str | None]],
    html: bool,
) -> _AttemptOutcome:
    if html:
        return _CamoufoxSuccess(kind="success", url=final_url, body=final_html)

    try:
        title, body = extractor(final_html, final_url)
    except _EXTRACT_ERRORS as exc:
        return _CamoufoxFailure(
            kind="failure",
            reason=format_error_reason(exc),
            retryable=False,
        )

    markdown = format_camoufox_markdown(final_url, body or "", title)
    return _CamoufoxSuccess(kind="success", url=final_url, body=markdown)


def _open_failure(exc: BaseException) -> _CamoufoxFailure:
    if is_timeout_error(exc):
        return _CamoufoxFailure(kind="failure", reason="timeout", retryable=True)
    return _CamoufoxFailure(
        kind="failure",
        reason=format_error_reason(exc),
        retryable=True,
        disconnected=is_browser_disconnect_error(exc),
    )


def _single_line(text: str) -> str:
    return _LINE_BREAK_RE.sub(" ", text)
