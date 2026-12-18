from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from stealthweb.signals import check_deadline, current_deadline

if TYPE_CHECKING:
    import httpx

BackendName = Literal[
    "reddit",
    "stackoverflow",
    "youtube",
    "fxtwitter",
    "twifork",
    "github",
    "hackernews",
    "wikipedia",
    "arxiv",
    "rss",
    "camoufox",
]

HTTP_REQUEST_TIMEOUT_SEC = 15.0
DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; stealthweb/0.1)"

_HTTP_ERROR_STATUS_MIN = 400
_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\u2028\u2029]")


@dataclass(frozen=True)
class RouteMatch:
    backends: tuple[BackendName, ...]
    normalized_url: str
    params: dict[str, str]
    input_url: str


@dataclass(frozen=True)
class FetchFallback:
    backend: BackendName
    error: str


@dataclass(frozen=True)
class BackendOutcome:
    body: str
    url: str | None = None
    stage_failures: tuple[str, ...] = ()


@dataclass(frozen=True)
class FetchResponse:
    url: str
    backend: BackendName
    title: str | None
    body: str
    took_ms: int
    fallbacks: list[FetchFallback]


@dataclass(frozen=True)
class HttpResponseData:
    status_code: int
    text: str
    url: str
    headers: dict[str, str]


class InvalidFetchUrlError(Exception):
    pass


class BackendFailedError(Exception):
    def __init__(
        self,
        error: str,
        *,
        stage_failures: Sequence[str] | None = None,
    ) -> None:
        self.error = error
        self.stage_failures: tuple[str, ...] = tuple(stage_failures) if stage_failures else (error,)
        super().__init__(error)


class RssNotFeedError(Exception):
    pass


class FetchFailedError(Exception):
    def __init__(self, failures: Sequence[FetchFallback]) -> None:
        self.failures = list(failures)
        detail = "; ".join(f"{item.backend}: {item.error}" for item in self.failures)
        super().__init__(f"Fetch failed: {detail}")


def format_error_reason(exc: BaseException) -> str:
    if _is_timeout_exception(exc):
        return "timeout"
    message = _single_line(str(exc)).strip() or type(exc).__name__
    return f"error: {message}"


async def fetch_http(
    url: str,
    *,
    method: str = "GET",
    headers: Mapping[str, str] | None = None,
    params: Mapping[str, str] | None = None,
    json_body: Any = None,
    timeout_sec: float = HTTP_REQUEST_TIMEOUT_SEC,
    client: httpx.AsyncClient | None = None,
) -> HttpResponseData:
    request_headers = _merge_headers(headers)
    response = await _send_http_request(
        url=url,
        method=method,
        headers=request_headers,
        params=params,
        json_body=json_body,
        timeout_sec=timeout_sec,
        client=client,
    )
    if response.status_code >= _HTTP_ERROR_STATUS_MIN:
        raise BackendFailedError(f"http {response.status_code}")

    return HttpResponseData(
        status_code=response.status_code,
        text=response.text,
        url=str(response.url),
        headers=dict(response.headers),
    )


async def _send_http_request(
    *,
    url: str,
    method: str,
    headers: dict[str, str],
    params: Mapping[str, str] | None,
    json_body: Any,
    timeout_sec: float,
    client: httpx.AsyncClient | None,
) -> httpx.Response:
    import httpx

    check_deadline(current_deadline.get())
    try:
        async with asyncio.timeout(timeout_sec):
            client_context = nullcontext(client) if client is not None else httpx.AsyncClient()
            async with client_context as active_client:
                return await active_client.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json=json_body,
                    timeout=timeout_sec,
                    follow_redirects=True,
                )
    except (httpx.TimeoutException, TimeoutError) as exc:
        raise BackendFailedError("timeout") from exc
    except (httpx.HTTPError, OSError, ValueError) as exc:
        raise BackendFailedError(format_error_reason(exc)) from exc


def _merge_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    merged: dict[str, str] = {}
    if headers is not None:
        merged.update(headers)
    has_user_agent = any(key.lower() == "user-agent" for key in merged)
    if not has_user_agent:
        merged["User-Agent"] = DEFAULT_USER_AGENT
    return merged


def _is_timeout_exception(exc: BaseException) -> bool:
    import httpx

    return isinstance(exc, (TimeoutError, httpx.TimeoutException)) or (
        type(exc).__name__ == "TimeoutError"
    )


def _single_line(text: str) -> str:
    return _LINE_BREAK_RE.sub(" ", text)
