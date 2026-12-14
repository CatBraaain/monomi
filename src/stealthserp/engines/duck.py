# This file ports the DuckDuckGo result parser and search URL builder from openserp
# (https://github.com/karust/openserp) at commit 0f9eefd2691b47e5e77a8251aa8256b36ce869b2.
# openserp is Copyright (c) 2023 Rustem Kamalov and is distributed under the MIT License.

from urllib.parse import SplitResult, urlencode

import soupsieve
from bs4 import BeautifulSoup, Tag

from stealthserp.engines.common import (
    SearchResult,
    decode_url_path,
    deduplicate_and_limit,
    first_query_param,
    get_tag_attr,
    normalize_lang,
    normalize_whitespace,
    parse_url,
)

DUCK_READY_SELECTORS: tuple[str, ...] = (
    "article[data-testid='result']",
    "div[data-testid='result']",
    "li[data-layout='organic']",
    "div.result",
)

_DEFAULT_DUCK_URL = "https://duckduckgo.com/"
_NO_RESULTS_SELECTORS = (
    "div[class*='no-results']",
    "[data-testid='no-results']",
    "div[data-result='no-results']",
)
_RESULT_SELECTORS = (
    (
        "article[data-testid='result'], article[data-testid='ad'], "
        "div[data-testid='result'], div[data-testid='ad']"
    ),
    "article[data-testid='result']",
    "article[data-testid='ad']",
    "div[data-testid='result']",
    "div[data-testid='ad']",
    "li[data-layout='organic'], li[data-layout='ad']",
    "li[data-layout='organic']",
    "li[data-layout='ad']",
    "div.result",
)
_TITLE_SELECTORS = ("h2", ".result__title", ".result__a")
_DESC_SELECTORS = ("div[data-result='snippet']", ".result__snippet", ".result__body")
_LINK_SELECTORS = ("a[data-testid='result-title-a']", "a.result__a", "h2 a", "h3 a")
_AD_BADGE_SELECTORS = (
    "article[data-testid='ad']",
    "li[data-layout='ad']",
    "div[data-testid='ad']",
    "[data-testid='ad-badge']",
    ".ad-badge",
    ".result--ad",
)

_AD_CLICK_PATH = "/y.js"
_REDIRECT_PATH = "/l/"
_JAVASCRIPT_PREFIX = "javascript:"

_DUCK_KL_BY_LANG: dict[str, str] = {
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
    if query == "":
        raise ValueError("empty query")

    params: list[tuple[str, str]] = [("ia", "web")]
    normalized_lang = normalize_lang(lang)
    if normalized_lang is not None:
        kl = _DUCK_KL_BY_LANG.get(normalized_lang)
        if kl is not None:
            params.append(("kl", kl))
    params.extend([("q", query), ("t", "h")])
    return f"https://duckduckgo.com/?{urlencode(params)}"


def parse_duck_html(html: str, search_url: str = _DEFAULT_DUCK_URL) -> list[SearchResult]:
    soup = BeautifulSoup(html, "html.parser")
    if any(soup.select_one(selector) is not None for selector in _NO_RESULTS_SELECTORS):
        return []

    result_selector = _first_matching_selector(soup, _RESULT_SELECTORS)
    if result_selector is None:
        return []

    results: list[SearchResult] = []
    for row in soup.select(result_selector):
        href = _extract_href(row)
        if href == "" or href == "#" or href.startswith(_JAVASCRIPT_PREFIX):
            continue

        title = _first_text(row, _TITLE_SELECTORS)
        if title == "":
            continue

        if _has_ad_marker(row) or _is_ad_click_url(href):
            continue

        snippet = _first_text(row, _DESC_SELECTORS)
        results.append(
            SearchResult(
                rank=len(results) + 1,
                title=title,
                url=_unwrap_redirect_url(href, search_url),
                snippet=snippet,
            )
        )

    return deduplicate_and_limit(results)


def _first_matching_selector(soup: BeautifulSoup, selectors: tuple[str, ...]) -> str | None:
    for selector in selectors:
        if soup.select_one(selector) is not None:
            return selector
    return None


def _first_text(row: Tag, selectors: tuple[str, ...]) -> str:
    for selector in selectors:
        tag = row.select_one(selector)
        if tag is None:
            continue
        text = normalize_whitespace(tag.get_text())
        if text != "":
            return text
    return ""


def _extract_href(row: Tag) -> str:
    for selector in _LINK_SELECTORS:
        tag = row.select_one(selector)
        if tag is None:
            continue
        href = get_tag_attr(tag, "href")
        if href != "":
            return href.strip()
    return ""


def _has_ad_marker(row: Tag) -> bool:
    return any(
        soupsieve.match(selector, row) or row.select_one(selector) is not None
        for selector in _AD_BADGE_SELECTORS
    )


def _is_ad_click_url(href: str) -> bool:
    parsed = parse_url(href, _DEFAULT_DUCK_URL)
    if parsed is None or parsed.hostname is None:
        return False
    return (
        _is_duck_hostname(parsed.hostname.lower())
        and decode_url_path(parsed.path) == _AD_CLICK_PATH
    )


def _unwrap_redirect_url(href: str, search_url: str) -> str:
    parsed = parse_url(href, search_url)
    if parsed is None:
        return href
    return _get_redirect_target(parsed) or href


def _get_redirect_target(parsed: SplitResult) -> str | None:
    if parsed.hostname is None or not _is_duck_hostname(parsed.hostname.lower()):
        return None
    if decode_url_path(parsed.path) != _REDIRECT_PATH:
        return None
    target = first_query_param(parsed.query, "uddg")
    if target is None or target == "":
        return None
    return target


def _is_duck_hostname(hostname: str) -> bool:
    return hostname == "duckduckgo.com" or hostname.endswith(".duckduckgo.com")
