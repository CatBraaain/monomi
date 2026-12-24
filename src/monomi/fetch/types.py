from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

BackendName = Literal[
    "reddit",
    "stackoverflow",
    "stackexchange",
    "youtube",
    "fxtwitter",
    "github",
    "gitlab",
    "devto",
    "hackernews",
    "wikipedia",
    "arxiv",
    "rss",
    "camoufox",
]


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
    warn_on_success: bool = False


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
        warn_on_success: bool = False,
    ) -> None:
        self.error = error
        self.warn_on_success = warn_on_success
        self.stage_failures: tuple[str, ...] = tuple(stage_failures) if stage_failures else (error,)
        super().__init__(error)


class RssNotFeedError(Exception):
    pass


class FetchFailedError(Exception):
    def __init__(self, failures: Sequence[FetchFallback]) -> None:
        self.failures = list(failures)
        detail = "; ".join(f"{item.backend}: {item.error}" for item in self.failures)
        super().__init__(f"Fetch failed: {detail}")
