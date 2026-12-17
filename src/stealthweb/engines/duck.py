from urllib.parse import parse_qs, urlencode

from bs4.element import Tag

from stealthweb.engines.common import (
    SearchHtml,
    SearchResult,
    as_search_html,
    deduplicate_and_limit,
    display_url_for_href,
    is_absolute_http_url,
    is_duck_host,
    join_url,
    normalize_lang,
    normalize_whitespace,
    normalized_path,
    split_url,
    url_host,
)

DUCK_SEARCH_URL = "https://duckduckgo.com/"
DUCK_READY_SELECTORS: tuple[str, ...] = (
    "article[data-testid='result']",
    "div[data-testid='result']",
    "li[data-layout='organic']",
    "div.result",
)
_ROW_SELECTOR = ", ".join(DUCK_READY_SELECTORS)
_TITLE_LINK_SELECTOR = "h2 a"
_SNIPPET_SELECTOR = "div[data-result='snippet'], div.result__snippet"
_NO_RESULTS_SELECTOR = "[data-testid='no-results']"
_AD_MARKER_SELECTOR = (
    "[data-testid='ad'], [data-testid='ad-badge'], [data-layout='ad'], "
    "[class~='result--ad'], [class~='ad-badge']"
)
_AD_TESTIDS = ("ad", "ad-badge")
_AD_LAYOUT = "ad"
_AD_CLASSES = ("result--ad", "ad-badge")
_REDIRECT_PATH = "/l"
_AD_SCRIPT_PATH = "/y.js"
_KL_BY_LANG = {
    "en": "us-en",
    "de": "de-de",
    "fr": "fr-fr",
    "es": "es-es",
    "it": "it-it",
    "nl": "nl-nl",
    "pt": "pt-pt",
    "ru": "ru-ru",
    "pl": "pl-pl",
    "cs": "cz-cs",
    "sk": "sk-sk",
    "hu": "hu-hu",
    "ro": "ro-ro",
    "da": "dk-da",
    "sv": "se-sv",
    "no": "no-no",
    "fi": "fi-fi",
    "tr": "tr-tr",
    "el": "gr-el",
    "he": "il-he",
    "ar": "xa-ar",
    "zh": "cn-zh",
    "ja": "jp-ja",
    "ko": "kr-ko",
}


def build_duck_url(query: str, lang: str | None = None) -> str:
    if not query:
        raise ValueError("empty query")
    params: list[tuple[str, str]] = [("ia", "web")]
    if kl := _KL_BY_LANG.get(normalize_lang(lang) or ""):
        params.append(("kl", kl))
    params.extend([("q", query), ("t", "h")])
    return f"{DUCK_SEARCH_URL}?{urlencode(params)}"


def parse_duck_html(
    html: str | SearchHtml, search_url: str = DUCK_SEARCH_URL
) -> list[SearchResult]:
    soup = as_search_html(html).soup
    if soup.select_one(_NO_RESULTS_SELECTOR) is not None:
        return []
    results: list[SearchResult] = []
    for row in soup.select(_ROW_SELECTOR):
        result = _parse_row(row, search_url)
        if result is not None:
            results.append(result)
    return deduplicate_and_limit(results)


def _parse_row(row: Tag, search_url: str) -> SearchResult | None:
    link = row.select_one(_TITLE_LINK_SELECTOR)
    href = link.get("href") if link is not None else None
    if link is None or not isinstance(href, str) or not href or href.startswith("#"):
        return None
    resolved = join_url(search_url, href)
    if resolved is None or not is_absolute_http_url(resolved) or _is_ad_row(row, resolved):
        return None
    snippet = row.select_one(_SNIPPET_SELECTOR)
    return SearchResult(
        rank=0,
        title=normalize_whitespace(link.get_text()),
        url=_redirect_target(resolved) or href,
        snippet=normalize_whitespace(snippet.get_text()) if snippet is not None else "",
        display_url=display_url_for_href(href, search_url),
    )


def _is_ad_row(row: Tag, resolved_href: str) -> bool:
    if row.select_one(_AD_MARKER_SELECTOR) is not None:
        return True
    if any(_has_ad_marker(tag) for tag in (row, *row.parents)):
        return True
    return _is_ad_link(resolved_href)


def _has_ad_marker(tag: object) -> bool:
    if not isinstance(tag, Tag):
        return False
    testid = tag.get("data-testid")
    layout = tag.get("data-layout")
    classes = tag.get("class") or []
    is_ad_container = isinstance(testid, str) and testid in _AD_TESTIDS
    is_ad_layout = isinstance(layout, str) and layout == _AD_LAYOUT
    return is_ad_container or is_ad_layout or any(ad_class in classes for ad_class in _AD_CLASSES)


def _redirect_target(url: str) -> str | None:
    parts = split_url(url)
    if parts is None or not is_duck_host(url_host(url)) or normalized_path(url) != _REDIRECT_PATH:
        return None
    targets = parse_qs(parts.query).get("uddg", [])
    return targets[0] if targets and is_absolute_http_url(targets[0]) else None


def _is_ad_link(url: str) -> bool:
    return is_duck_host(url_host(url)) and normalized_path(url) == _AD_SCRIPT_PATH
