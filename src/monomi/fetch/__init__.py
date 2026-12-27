from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from monomi.browser.render import (
        CHALLENGE_POLL_INTERVAL_SEC,
        NETWORKIDLE_WAIT_SEC,
        PAGE_LOAD_WAIT_SEC,
    )
    from monomi.fetch.camoufox_backend import (
        PAGE_OPEN_TIMEOUT_MS,
        extract_html_markdown,
        fetch_via_camoufox,
    )
    from monomi.fetch.format import (
        extract_title_from_markdown,
        format_camoufox_markdown,
        format_error_reason,
        format_fetch_json,
    )
    from monomi.fetch.http import DEFAULT_USER_AGENT, HTTP_REQUEST_TIMEOUT_SEC, fetch_http
    from monomi.fetch.router import X_FUNCTION_PAGES, route_url, validate_fetch_url
    from monomi.fetch.runner import BackendHandler, execute_fetch
    from monomi.fetch.types import (
        BackendFailedError,
        BackendName,
        BackendOutcome,
        FetchFailedError,
        FetchFallback,
        FetchResponse,
        HttpResponseData,
        InvalidFetchUrlError,
        RouteMatch,
        RssNotFeedError,
    )

__all__ = [
    "CHALLENGE_POLL_INTERVAL_SEC",
    "DEFAULT_USER_AGENT",
    "HTTP_REQUEST_TIMEOUT_SEC",
    "NETWORKIDLE_WAIT_SEC",
    "PAGE_LOAD_WAIT_SEC",
    "PAGE_OPEN_TIMEOUT_MS",
    "X_FUNCTION_PAGES",
    "BackendFailedError",
    "BackendHandler",
    "BackendName",
    "BackendOutcome",
    "FetchFailedError",
    "FetchFallback",
    "FetchResponse",
    "HttpResponseData",
    "InvalidFetchUrlError",
    "RouteMatch",
    "RssNotFeedError",
    "execute_fetch",
    "extract_html_markdown",
    "extract_title_from_markdown",
    "fetch_http",
    "fetch_via_camoufox",
    "format_camoufox_markdown",
    "format_error_reason",
    "format_fetch_json",
    "route_url",
    "validate_fetch_url",
]


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


if not TYPE_CHECKING:

    def __getattr__(name: str) -> Any:
        if name not in __all__:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

        if name in {
            "CHALLENGE_POLL_INTERVAL_SEC",
            "NETWORKIDLE_WAIT_SEC",
            "PAGE_LOAD_WAIT_SEC",
        }:
            module = "..browser.render"
        elif name in {
            "PAGE_OPEN_TIMEOUT_MS",
            "extract_html_markdown",
            "fetch_via_camoufox",
        }:
            module = ".camoufox_backend"
        elif name in {
            "extract_title_from_markdown",
            "format_camoufox_markdown",
            "format_error_reason",
            "format_fetch_json",
        }:
            module = ".format"
        elif name in {"DEFAULT_USER_AGENT", "HTTP_REQUEST_TIMEOUT_SEC", "fetch_http"}:
            module = ".http"
        elif name in {"X_FUNCTION_PAGES", "route_url", "validate_fetch_url"}:
            module = ".router"
        elif name in {"BackendHandler", "execute_fetch"}:
            module = ".runner"
        else:
            module = ".types"

        value = getattr(import_module(module, __name__), name)
        globals()[name] = value
        return value
