from __future__ import annotations

import importlib
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from functools import partial
from typing import TYPE_CHECKING

from stealthweb.fetch.format import extract_title_from_markdown, format_error_reason
from stealthweb.fetch.http import fetch_http_scope
from stealthweb.fetch.router import route_url, validate_fetch_url
from stealthweb.fetch.types import (
    BackendFailedError,
    BackendName,
    BackendOutcome,
    FetchFailedError,
    FetchFallback,
    FetchResponse,
    InvalidFetchUrlError,
    RouteMatch,
    RssNotFeedError,
)
from stealthweb.signals import DeadlineExceededError, check_deadline, current_deadline

if TYPE_CHECKING:
    from playwright.async_api import StorageStateCookie

    from stealthweb.browser.session import BrowserClient, BrowserSession

BackendHandler = Callable[[RouteMatch, "BrowserClient | None"], Awaitable[BackendOutcome]]

_MS_PER_SEC = 1000.0
_BACKEND_IMPORT_SPECS: dict[BackendName, tuple[str, str]] = {
    "reddit": ("stealthweb.fetch.reddit", "fetch_reddit"),
    "stackoverflow": ("stealthweb.fetch.stackoverflow", "fetch_stackoverflow"),
    "stackexchange": ("stealthweb.fetch.stackoverflow", "fetch_stackoverflow"),
    "youtube": ("stealthweb.fetch.youtube", "fetch_youtube"),
    "fxtwitter": ("stealthweb.fetch.twitter", "fetch_fxtwitter"),
    "github": ("stealthweb.fetch.github", "fetch_github"),
    "gitlab": ("stealthweb.fetch.gitlab", "fetch_gitlab"),
    "devto": ("stealthweb.fetch.devto", "fetch_devto"),
    "hackernews": ("stealthweb.fetch.hackernews", "fetch_hackernews"),
    "wikipedia": ("stealthweb.fetch.wikipedia", "fetch_wikipedia"),
    "arxiv": ("stealthweb.fetch.arxiv", "fetch_arxiv"),
    "rss": ("stealthweb.fetch.rss", "fetch_rss"),
}


@fetch_http_scope()
async def execute_fetch(
    url: str,
    *,
    session: BrowserClient | None = None,
    no_adapters: bool = False,
    html: bool = False,
    cookies: list[StorageStateCookie] | None = None,
    backend_overrides: Mapping[BackendName, BackendHandler] | None = None,
    deadline: float | None = None,
) -> FetchResponse:
    if html or no_adapters or cookies is not None:
        validated_url = validate_fetch_url(url)
        route = RouteMatch(
            backends=("camoufox",), normalized_url=validated_url, params={}, input_url=validated_url
        )
    else:
        route = route_url(url)

    fallbacks: list[FetchFallback] = []
    last_failures: list[FetchFallback] = []
    owned_session: BrowserSession | None = None
    active_session = session
    deadline_token = current_deadline.set(deadline)

    try:
        for backend in route.backends:
            check_deadline(deadline)
            handler = _resolve_backend_handler(backend, backend_overrides, cookies or [], html)
            if backend == "camoufox" and active_session is None:
                from stealthweb.browser.session import BrowserSession

                owned_session = BrowserSession()
                active_session = owned_session

            attempt_started_at = time.monotonic()
            try:
                outcome = await handler(route, active_session)
            except (InvalidFetchUrlError, DeadlineExceededError):
                raise
            except RssNotFeedError:
                fallbacks.append(
                    FetchFallback(
                        backend=backend,
                        error="response is not a feed (no RSS/Atom entries)",
                    )
                )
                continue
            except BackendFailedError as exc:
                for stage_error in exc.stage_failures:
                    fallbacks.append(
                        FetchFallback(
                            backend=backend, error=stage_error, warn_on_success=exc.warn_on_success
                        )
                    )
                last_failures.append(FetchFallback(backend=backend, error=exc.error))
                continue
            except Exception as exc:
                from stealthweb.browser.session import BrowserLaunchError, redact_browser_secrets

                if isinstance(exc, BrowserLaunchError):
                    raise
                reason = redact_browser_secrets(format_error_reason(exc))
                fallbacks.append(FetchFallback(backend=backend, error=reason))
                last_failures.append(FetchFallback(backend=backend, error=reason))
                continue

            if backend == "camoufox":
                from stealthweb.fetch.camoufox_backend import CamoufoxOutcome

                if isinstance(outcome, CamoufoxOutcome):
                    attempt_started_at = outcome.attempt_started_at
            took_ms = max(0, round((time.monotonic() - attempt_started_at) * _MS_PER_SEC))
            for stage_error in outcome.stage_failures:
                fallbacks.append(FetchFallback(backend=backend, error=stage_error))

            final_url = outcome.url if outcome.url is not None else route.normalized_url
            title = None if html else extract_title_from_markdown(outcome.body)
            return FetchResponse(
                url=final_url,
                backend=backend,
                title=title,
                body=outcome.body,
                took_ms=took_ms,
                fallbacks=fallbacks,
            )

        raise FetchFailedError(last_failures)
    finally:
        current_deadline.reset(deadline_token)
        if owned_session is not None:
            warnings = await owned_session.close()
            for warning in warnings:
                print(f"Warning: {warning}", file=sys.stderr)


def _resolve_backend_handler(
    backend: BackendName,
    backend_overrides: Mapping[BackendName, BackendHandler] | None,
    cookies: list[StorageStateCookie],
    html: bool,
) -> BackendHandler:
    if backend_overrides is not None and backend in backend_overrides:
        return backend_overrides[backend]
    if backend == "camoufox":
        return partial(_camoufox_backend_handler, cookies=cookies, html=html)
    module_name, attr_name = _BACKEND_IMPORT_SPECS[backend]
    module = importlib.import_module(module_name)
    handler: BackendHandler = getattr(module, attr_name)
    return handler


async def _camoufox_backend_handler(
    route: RouteMatch,
    session: BrowserClient | None,
    *,
    cookies: list[StorageStateCookie],
    html: bool,
) -> BackendOutcome:
    from stealthweb.fetch.camoufox_backend import fetch_via_camoufox

    if session is None:
        raise RuntimeError("BrowserSession is required for camoufox backend")
    if html:
        return await fetch_via_camoufox(session, route.input_url, cookies=cookies, html=True)
    return await fetch_via_camoufox(session, route.input_url, cookies=cookies)
