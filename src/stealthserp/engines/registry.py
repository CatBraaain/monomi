from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from stealthserp.engines.bing import BING_READY_SELECTORS, build_bing_url, parse_bing_html
from stealthserp.engines.common import EngineName, ResultUrlResolution, SearchResult
from stealthserp.engines.duck import DUCK_READY_SELECTORS, build_duck_url, parse_duck_html
from stealthserp.engines.google import (
    GOOGLE_READY_SELECTORS,
    build_google_url,
    parse_google_html,
    resolve_google_result_urls,
)

ENGINE_ORDER: tuple[EngineName, ...] = ("google", "duckduckgo", "bing")

ResolveUrls = Callable[[Any, list[SearchResult]], Awaitable[ResultUrlResolution]]


@dataclass(frozen=True)
class EngineSpec:
    name: EngineName
    ready_selectors: tuple[str, ...]
    build_url: Callable[[str, str | None], str]
    parse_html: Callable[[str, str], list[SearchResult]]
    resolve_urls: ResolveUrls | None = None


_ENGINES: dict[EngineName, EngineSpec] = {
    "google": EngineSpec(
        name="google",
        ready_selectors=GOOGLE_READY_SELECTORS,
        build_url=build_google_url,
        parse_html=parse_google_html,
        resolve_urls=resolve_google_result_urls,
    ),
    "duckduckgo": EngineSpec(
        name="duckduckgo",
        ready_selectors=DUCK_READY_SELECTORS,
        build_url=build_duck_url,
        parse_html=parse_duck_html,
    ),
    "bing": EngineSpec(
        name="bing",
        ready_selectors=BING_READY_SELECTORS,
        build_url=build_bing_url,
        parse_html=parse_bing_html,
    ),
}


def get_engine(name: EngineName) -> EngineSpec:
    engine = _ENGINES.get(name)
    if engine is None:
        raise ValueError(f"Unknown search engine: {name!r}")
    return engine
