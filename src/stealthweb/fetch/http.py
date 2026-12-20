from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from stealthweb.fetch.format import format_error_reason
from stealthweb.fetch.types import BackendFailedError, HttpResponseData
from stealthweb.signals import check_deadline, current_deadline

if TYPE_CHECKING:
    import httpx

HTTP_REQUEST_TIMEOUT_SEC = 15.0
DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; stealthweb/0.1)"

_HTTP_ERROR_STATUS_MIN = 400


class HttpStatusError(BackendFailedError):
    def __init__(self, response: httpx.Response) -> None:
        super().__init__(f"http {response.status_code}")
        self.status_code = response.status_code
        self.headers = response.headers


@dataclass
class _FetchHttpScope:
    client: httpx.AsyncClient | None = None

    def client_for_request(self) -> httpx.AsyncClient:
        if self.client is None:
            import httpx

            self.client = httpx.AsyncClient()
        else:
            self.client.cookies.clear()
        return self.client


_http_scope: ContextVar[_FetchHttpScope | None] = ContextVar("stealthweb_http_scope", default=None)


@asynccontextmanager
async def fetch_http_scope() -> AsyncGenerator[None]:
    scope = _FetchHttpScope()
    token = _http_scope.set(scope)
    try:
        yield
    finally:
        _http_scope.reset(token)
        if scope.client is not None:
            await scope.client.aclose()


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
        raise HttpStatusError(response)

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
            scope = _http_scope.get()
            if client is None and scope is not None:
                client = scope.client_for_request()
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
