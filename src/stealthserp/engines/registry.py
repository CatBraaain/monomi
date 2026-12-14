from collections.abc import Callable
from dataclasses import dataclass

from stealthserp.engines.bing import BING_READY_SELECTORS, build_bing_url, parse_bing_html
from stealthserp.engines.common import EngineName, SearchResult
from stealthserp.engines.duck import DUCK_READY_SELECTORS, build_duck_url, parse_duck_html
from stealthserp.engines.google import GOOGLE_READY_SELECTORS, build_google_url, parse_google_html

ENGINE_ORDER: tuple[EngineName, ...] = ("google", "duck", "bing")


@dataclass(frozen=True)
class EngineSpec:
    name: EngineName
    ready_selectors: tuple[str, ...]
    build_url: Callable[[str, str | None], str]
    parse_html: Callable[[str, str], list[SearchResult]]


_ENGINES: dict[EngineName, EngineSpec] = {
    "google": EngineSpec(
        name="google",
        ready_selectors=GOOGLE_READY_SELECTORS,
        build_url=build_google_url,
        parse_html=parse_google_html,
    ),
    "duck": EngineSpec(
        name="duck",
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
