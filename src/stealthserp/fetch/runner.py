import importlib
import sys
import time
from collections.abc import Awaitable, Callable, Mapping

from stealthserp.browser.session import BrowserClient, BrowserLaunchError, BrowserSession
from stealthserp.fetch.camoufox_backend import CamoufoxOutcome, fetch_via_camoufox
from stealthserp.fetch.format import extract_title_from_markdown
from stealthserp.fetch.router import route_url, validate_fetch_url
from stealthserp.fetch.types import (
    BackendFailedError,
    BackendName,
    BackendOutcome,
    FetchFailedError,
    FetchFallback,
    FetchResponse,
    InvalidFetchUrlError,
    RouteMatch,
    RssNotFeedError,
    format_error_reason,
)
from stealthserp.signals import DeadlineExceededError, check_deadline, current_deadline

BackendHandler = Callable[[RouteMatch, BrowserClient | None], Awaitable[BackendOutcome]]

_MS_PER_SEC = 1000.0
_BACKEND_IMPORT_SPECS: dict[BackendName, tuple[str, str]] = {
    "reddit": ("stealthserp.fetch.reddit", "fetch_reddit"),
    "stackoverflow": ("stealthserp.fetch.stackoverflow", "fetch_stackoverflow"),
    "youtube": ("stealthserp.fetch.youtube", "fetch_youtube"),
    "fxtwitter": ("stealthserp.fetch.twitter", "fetch_fxtwitter"),
    "twifork": ("stealthserp.fetch.twitter", "fetch_twifork"),
    "github": ("stealthserp.fetch.github", "fetch_github"),
    "hackernews": ("stealthserp.fetch.hackernews", "fetch_hackernews"),
    "wikipedia": ("stealthserp.fetch.wikipedia", "fetch_wikipedia"),
    "arxiv": ("stealthserp.fetch.arxiv", "fetch_arxiv"),
    "rss": ("stealthserp.fetch.rss", "fetch_rss"),
}


async def execute_fetch(
    url: str,
    *,
    session: BrowserClient | None = None,
    backend_overrides: Mapping[BackendName, BackendHandler] | None = None,
    deadline: float | None = None,
) -> FetchResponse:
    validated_url = validate_fetch_url(url)
    route = route_url(validated_url)

    fallbacks: list[FetchFallback] = []
    last_failures: list[FetchFallback] = []
    owned_session: BrowserSession | None = None
    active_session = session
    deadline_token = current_deadline.set(deadline)

    try:
        for backend in route.backends:
            check_deadline(deadline)
            handler = _resolve_backend_handler(backend, backend_overrides)
            if backend == "camoufox" and active_session is None:
                owned_session = BrowserSession()
                active_session = owned_session

            attempt_started_at = time.monotonic()
            try:
                outcome = await handler(route, active_session)
            except (BrowserLaunchError, InvalidFetchUrlError, DeadlineExceededError):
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
                    fallbacks.append(FetchFallback(backend=backend, error=stage_error))
                last_failures.append(FetchFallback(backend=backend, error=exc.error))
                continue
            except Exception as exc:  # noqa: BLE001
                reason = format_error_reason(exc)
                fallbacks.append(FetchFallback(backend=backend, error=reason))
                last_failures.append(FetchFallback(backend=backend, error=reason))
                continue

            if isinstance(outcome, CamoufoxOutcome):
                attempt_started_at = outcome.attempt_started_at
            took_ms = max(0, round((time.monotonic() - attempt_started_at) * _MS_PER_SEC))
            for stage_error in outcome.stage_failures:
                fallbacks.append(FetchFallback(backend=backend, error=stage_error))

            final_url = outcome.url if outcome.url is not None else route.normalized_url
            title = extract_title_from_markdown(outcome.body)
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
) -> BackendHandler:
    if backend_overrides is not None and backend in backend_overrides:
        return backend_overrides[backend]
    return _load_backend_handler(backend)


def _load_backend_handler(backend: BackendName) -> BackendHandler:
    if backend == "camoufox":
        return _camoufox_backend_handler
    module_name, attr_name = _BACKEND_IMPORT_SPECS[backend]
    module = importlib.import_module(module_name)
    handler: BackendHandler = getattr(module, attr_name)
    return handler


async def _camoufox_backend_handler(
    route: RouteMatch,
    session: BrowserClient | None,
) -> BackendOutcome:
    if session is None:
        raise RuntimeError("BrowserSession is required for camoufox backend")
    return await fetch_via_camoufox(session, route.input_url)
