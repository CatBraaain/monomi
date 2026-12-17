from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from stealthweb.engines.bing import BING_READY_SELECTORS, build_bing_url, parse_bing_html
from stealthweb.engines.brave import BRAVE_READY_SELECTORS, build_brave_url, parse_brave_html
from stealthweb.engines.common import EngineName, ResultUrlResolution, SearchHtml, SearchResult
from stealthweb.engines.duck import DUCK_READY_SELECTORS, build_duck_url, parse_duck_html
from stealthweb.engines.google import (
    GOOGLE_READY_SELECTORS,
    build_google_url,
    parse_google_html,
    resolve_google_result_urls,
)
from stealthweb.engines.startpage import (
    STARTPAGE_READY_SELECTORS,
    build_startpage_url,
    parse_startpage_html,
)

ENGINE_ORDER: tuple[EngineName, ...] = ("google", "startpage", "duckduckgo", "bing", "brave")

ResolveUrls = Callable[[Any, list[SearchResult]], Awaitable[ResultUrlResolution]]


@dataclass(frozen=True)
class EngineSpec:
    name: EngineName
    ready_selectors: tuple[str, ...]
    build_url: Callable[[str, str | None], str]
    parse_html: Callable[[str, str], list[SearchResult]]
    resolve_urls: ResolveUrls | None = None

    def parse_snapshot(self, html: SearchHtml, url: str) -> list[SearchResult]:
        for parser in _BUILTIN_PARSERS:
            if self.parse_html is parser:
                return parser(html, url)
        return self.parse_html(html.source, url)


_BUILTIN_PARSERS = (
    parse_google_html,
    parse_startpage_html,
    parse_duck_html,
    parse_bing_html,
    parse_brave_html,
)


_ENGINES: dict[EngineName, EngineSpec] = {
    "google": EngineSpec(
        name="google",
        ready_selectors=GOOGLE_READY_SELECTORS,
        build_url=build_google_url,
        parse_html=parse_google_html,
        resolve_urls=resolve_google_result_urls,
    ),
    "startpage": EngineSpec(
        name="startpage",
        ready_selectors=STARTPAGE_READY_SELECTORS,
        build_url=build_startpage_url,
        parse_html=parse_startpage_html,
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
    "brave": EngineSpec(
        name="brave",
        ready_selectors=BRAVE_READY_SELECTORS,
        build_url=build_brave_url,
        parse_html=parse_brave_html,
    ),
}


def get_engine(name: EngineName) -> EngineSpec:
    engine = _ENGINES.get(name)
    if engine is None:
        raise ValueError(f"Unknown search engine: {name!r}")
    return engine
