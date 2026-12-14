from stealthserp.engines.bing import BING_READY_SELECTORS, build_bing_url, parse_bing_html
from stealthserp.engines.common import (
    EngineName,
    SearchResult,
    deduplicate_and_limit,
    normalize_lang,
    normalize_whitespace,
)
from stealthserp.engines.duck import DUCK_READY_SELECTORS, build_duck_url, parse_duck_html
from stealthserp.engines.google import GOOGLE_READY_SELECTORS, build_google_url, parse_google_html
from stealthserp.engines.registry import ENGINE_ORDER, EngineSpec, get_engine

__all__ = [
    "BING_READY_SELECTORS",
    "DUCK_READY_SELECTORS",
    "ENGINE_ORDER",
    "GOOGLE_READY_SELECTORS",
    "EngineName",
    "EngineSpec",
    "SearchResult",
    "build_bing_url",
    "build_duck_url",
    "build_google_url",
    "deduplicate_and_limit",
    "get_engine",
    "normalize_lang",
    "normalize_whitespace",
    "parse_bing_html",
    "parse_duck_html",
    "parse_google_html",
]
