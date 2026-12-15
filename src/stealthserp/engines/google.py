# This file ports the Google result parser and search URL builder from openserp
# (https://github.com/karust/openserp) at commit 0f9eefd2691b47e5e77a8251aa8256b36ce869b2.
# openserp is Copyright (c) 2023 Rustem Kamalov and is distributed under the MIT License.

import asyncio
import re
from dataclasses import replace
from typing import Any
from urllib.parse import SplitResult, urlencode, urlunsplit

import soupsieve
from bs4 import BeautifulSoup, Tag
from playwright.async_api import Error as PlaywrightError

from stealthserp.engines.common import (
    DEFAULT_RESULT_LIMIT,
    GOOGLE_REDIRECT_PARAMS,
    ResultUrlResolution,
    SearchResult,
    decode_url_path,
    first_query_param,
    get_tag_attr,
    has_valid_hostname,
    is_google_host,
    is_http_scheme,
    normalize_lang,
    parse_url,
)

_WEB_ROW_SELECTOR = "div.tF2Cxc:not(:has(div.tF2Cxc))"
_VIDEO_ROW_SELECTOR = "div.PmEWq"
_ORGANIC_ROW_SELECTOR = f"{_WEB_ROW_SELECTOR}, {_VIDEO_ROW_SELECTOR}"
_BROAD_RESULTS_SELECTOR = "div[data-hveid][data-ved]"
_BROAD_ROW_LINKED_TITLE_SELECTOR = "div[data-hveid][data-ved] a h3"
_AD_SELECTOR = "div[data-text-ad], [data-text-ad]"
_TITLE_SELECTOR = "h3"
_DESC_PRIMARY_SELECTOR = "div[data-sncf='1'] div"
_DESC_FALLBACK_SELECTORS = ("div.ITZIwc", "div.VwiC3b")
_NO_RESULTS_SELECTOR = "#botstuff, #topstuff, .mnr-c"
_RESULT_STATS_SELECTOR = "div#result-stats"

GOOGLE_READY_SELECTORS: tuple[str, ...] = (
    _WEB_ROW_SELECTOR,
    _BROAD_ROW_LINKED_TITLE_SELECTOR,
)

OPAQUE_LINK_REQUEST_TIMEOUT_MS = 15_000
OPAQUE_LINK_RETRY_DELAY_SEC = 6.0

_GOOGLE_GL_BY_LANG: dict[str, str] = {
    "en": "us",
    "zh": "cn",
    "pt": "br",
    "ja": "jp",
    "ko": "kr",
}

_ZERO_RESULTS_RE = re.compile(r"\b0 results\b")
_NO_RESULTS_MARKER = "did not match any documents"
_URL_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_HTTP_ABSOLUTE_URL_RE = re.compile(r"^https?://[^/?#\\]", re.IGNORECASE)
_GOOGLE_AD_HOSTS = frozenset({"googleadservices.com", "www.googleadservices.com"})
_GOOGLE_AD_PATHS = frozenset({"/aclk", "/pagead/aclk"})
_GOOGLE_REDIRECT_PATHS = frozenset({"/url", "/goto"})


def build_google_url(query: str, lang: str | None = None) -> str:
    if query == "":
        raise ValueError("empty query")

    params: list[tuple[str, str]] = []
    normalized_lang = normalize_lang(lang)
    if normalized_lang is not None:
        gl = _GOOGLE_GL_BY_LANG.get(normalized_lang)
        if gl is not None:
            params.append(("gl", gl))
        params.append(("hl", normalized_lang))

    params.extend(
        [
            ("ie", "UTF-8"),
            ("oq", query),
            ("pws", "0"),
            ("q", query),
            ("sourceid", "chrome"),
        ]
    )
    return f"https://www.google.com/search?{urlencode(params)}"


def parse_google_html(html: str, search_url: str) -> list[SearchResult]:
    soup = BeautifulSoup(html, "html.parser")
    if _is_no_results_document(soup):
        return []

    web_rows = soup.select(_WEB_ROW_SELECTOR)
    if web_rows:
        rows = soup.select(_ORGANIC_ROW_SELECTOR)
    else:
        rows = soup.select(_BROAD_RESULTS_SELECTOR)

    results: list[SearchResult] = []
    for row in rows:
        title_tag = row.select_one(_TITLE_SELECTOR)
        if title_tag is None:
            continue

        link_tag = title_tag.find_parent("a")
        href = get_tag_attr(link_tag, "href").strip() if link_tag is not None else ""
        if href == "" or href == "#":
            continue

        is_ad = (
            soupsieve.match(_AD_SELECTOR, row)
            or row.select_one(_AD_SELECTOR) is not None
            or _is_google_ad_redirect(href, search_url)
        )
        if is_ad:
            continue

        raw_title = title_tag.get_text()
        raw_snippet = _extract_description(row, title_tag)

        results.append(
            SearchResult(
                rank=len(results) + 1,
                title=raw_title if raw_title.strip() else "",
                url=_resolve_result_url(href, search_url),
                snippet=raw_snippet if raw_snippet.strip() else "",
                type="video" if soupsieve.match(_VIDEO_ROW_SELECTOR, row) else "organic",
                original_href=href,
                cite=_first_text(row, "cite"),
                source_name=_first_text(row, "span.VuuXrf"),
            )
        )

        if len(results) == DEFAULT_RESULT_LIMIT:
            break

    return results


def is_opaque_google_redirect(url: str) -> bool:
    parsed = parse_url(url)
    if parsed is None or not _is_google_result_redirect(url, parsed):
        return False
    return _unwrap_google_redirect_target(parsed) is None


async def resolve_google_result_urls(
    context: Any, results: list[SearchResult]
) -> ResultUrlResolution:
    resolved_urls: dict[int, str] = {}
    warning: str | None = None
    opaque_indexes = [
        index for index, result in enumerate(results) if is_opaque_google_redirect(result.url)
    ]

    try:
        for index in opaque_indexes:
            url = results[index].url
            location = await _fetch_redirect_location(context, url)
            if location is None:
                await asyncio.sleep(OPAQUE_LINK_RETRY_DELAY_SEC)
                location = await _fetch_redirect_location(context, url)
            if location is None:
                break
            resolved_urls[index] = location
    except Exception as exc:  # noqa: BLE001
        warning = str(exc).strip() or type(exc).__name__

    unresolved_indexes = [index for index in opaque_indexes if index not in resolved_urls]
    resolved = [
        replace(result, url=resolved_urls[index]) if index in resolved_urls else result
        for index, result in enumerate(results)
        if index not in unresolved_indexes
    ]
    return ResultUrlResolution(results=resolved, warning=warning)


def _is_no_results_document(soup: BeautifulSoup) -> bool:
    stats_text = "".join(tag.get_text() for tag in soup.select(_RESULT_STATS_SELECTOR)).lower()
    if _ZERO_RESULTS_RE.search(stats_text) is not None:
        return True

    no_results_text = "".join(tag.get_text() for tag in soup.select(_NO_RESULTS_SELECTOR)).lower()
    text = no_results_text if no_results_text != "" else soup.get_text().lower()
    return _NO_RESULTS_MARKER in text or _ZERO_RESULTS_RE.search(text) is not None


def _first_text(row: Tag, selector: str) -> str:
    tag = row.select_one(selector)
    return tag.get_text().strip() if tag is not None else ""


def _extract_description(row: Tag, title_tag: Tag) -> str:
    primary = row.select_one(_DESC_PRIMARY_SELECTOR)
    if primary is not None:
        return primary.get_text()

    for fallback_selector in _DESC_FALLBACK_SELECTORS:
        fallback = row.select(fallback_selector)
        if fallback:
            return "".join(tag.get_text() for tag in fallback)

    title_parent = title_tag.parent
    if isinstance(title_parent, Tag) and title_parent.name == "a":
        grandparent = title_parent.parent
        title_parent = grandparent.parent if isinstance(grandparent, Tag) else None

    if not isinstance(title_parent, Tag):
        return ""

    next_sibling = title_parent.find_next_sibling()
    if not isinstance(next_sibling, Tag):
        return ""

    desc_div = next_sibling.find("div")
    if not isinstance(desc_div, Tag):
        return ""
    return desc_div.get_text()


def _is_google_ad_redirect(href: str, search_url: str) -> bool:
    parsed = parse_url(href, search_url)
    if parsed is None or not is_http_scheme(parsed.scheme):
        return False

    hostname = _normalize_hostname(parsed.hostname or "")
    pathname = _normalize_path(parsed.path)
    if pathname is None:
        return False
    if hostname in _GOOGLE_AD_HOSTS and pathname == "/pagead/aclk":
        return True

    is_google_target = _is_hostless_relative_href(href) or is_google_host(hostname)
    return is_google_target and pathname in _GOOGLE_AD_PATHS


def _resolve_result_url(href: str, search_url: str) -> str:
    parsed = parse_url(href, search_url)
    if parsed is None:
        return href

    if _is_google_result_redirect(href, parsed):
        unwrapped = _unwrap_google_redirect_target(parsed)
        if unwrapped is not None:
            return unwrapped

    if _URL_SCHEME_RE.match(href) is not None:
        return href
    return urlunsplit(parsed)


def _is_google_result_redirect(href: str, parsed: SplitResult) -> bool:
    if not is_http_scheme(parsed.scheme):
        return False
    pathname = _normalize_path(parsed.path)
    if pathname is None or pathname not in _GOOGLE_REDIRECT_PATHS:
        return False
    return _is_hostless_relative_href(href) or is_google_host(
        _normalize_hostname(parsed.hostname or "")
    )


def _unwrap_google_redirect_target(parsed: SplitResult) -> str | None:
    for param_name in GOOGLE_REDIRECT_PARAMS:
        raw_value = first_query_param(parsed.query, param_name)
        candidate = raw_value.strip() if raw_value is not None else ""
        if _is_http_absolute_url(candidate):
            return candidate
    return None


async def _fetch_redirect_location(context: Any, url: str) -> str | None:
    try:
        response = await context.request.get(
            url, max_redirects=0, timeout=OPAQUE_LINK_REQUEST_TIMEOUT_MS
        )
    except (PlaywrightError, TimeoutError, OSError):
        return None
    if not 300 <= response.status < 400:
        return None
    location = str(response.headers.get("location", "")).strip()
    return location if _is_http_absolute_url(location) else None


def _is_http_absolute_url(candidate: str) -> bool:
    if _HTTP_ABSOLUTE_URL_RE.match(candidate) is None:
        return False
    parsed = parse_url(candidate)
    return parsed is not None and is_http_scheme(parsed.scheme) and has_valid_hostname(parsed)


def _is_hostless_relative_href(href: str) -> bool:
    return _URL_SCHEME_RE.match(href) is None and not href.startswith("//")


def _normalize_hostname(hostname: str) -> str:
    return hostname.lower().removesuffix(".")


def _normalize_path(pathname: str) -> str | None:
    decoded = decode_url_path(pathname)
    if decoded is None:
        return None
    return decoded.lower().removesuffix("/")
