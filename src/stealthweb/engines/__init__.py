from stealthweb.engines.bing import BING_READY_SELECTORS, build_bing_url, parse_bing_html
from stealthweb.engines.brave import BRAVE_READY_SELECTORS, build_brave_url, parse_brave_html
from stealthweb.engines.common import (
    EngineName,
    SearchResult,
    deduplicate_and_limit,
    normalize_lang,
    normalize_whitespace,
)
from stealthweb.engines.duck import DUCK_READY_SELECTORS, build_duck_url, parse_duck_html
from stealthweb.engines.google import GOOGLE_READY_SELECTORS, build_google_url, parse_google_html
from stealthweb.engines.registry import ENGINE_ORDER, EngineSpec, get_engine
from stealthweb.engines.startpage import (
    STARTPAGE_READY_SELECTORS,
    build_startpage_url,
    parse_startpage_html,
)

__all__ = [
    "BING_READY_SELECTORS",
    "BRAVE_READY_SELECTORS",
    "DUCK_READY_SELECTORS",
    "ENGINE_ORDER",
    "GOOGLE_READY_SELECTORS",
    "STARTPAGE_READY_SELECTORS",
    "EngineName",
    "EngineSpec",
    "SearchResult",
    "build_bing_url",
    "build_brave_url",
    "build_duck_url",
    "build_google_url",
    "build_startpage_url",
    "deduplicate_and_limit",
    "get_engine",
    "normalize_lang",
    "normalize_whitespace",
    "parse_bing_html",
    "parse_brave_html",
    "parse_duck_html",
    "parse_google_html",
    "parse_startpage_html",
]
