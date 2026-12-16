import asyncio
from dataclasses import replace
from typing import Any
from urllib.parse import urlencode

from bs4 import BeautifulSoup
from bs4.element import Tag
from playwright.async_api import Error as PlaywrightError

from stealthweb.engines.common import (
    DEFAULT_RESULT_LIMIT,
    GOOGLE_REDIRECT_PARAMS,
    ResultUrlResolution,
    SearchResult,
    display_url_for_href,
    first_text,
    is_absolute_http_url,
    is_google_host,
    join_url,
    normalize_lang,
    normalize_whitespace,
    normalized_path,
    query_values,
    split_url,
    url_host,
)

GOOGLE_SEARCH_URL = "https://www.google.com/search"
GOOGLE_READY_SELECTORS: tuple[str, ...] = (
    "div.tF2Cxc:not(:has(div.tF2Cxc))",
    "div.PmEWq",
    "div[data-hveid][data-ved] a h3",
)
OPAQUE_LINK_REQUEST_TIMEOUT_MS = 15_000
OPAQUE_LINK_RETRY_DELAY_SEC = 6.0

_OPAQUE_LINK_REQUEST_ATTEMPTS = 2
_REDIRECT_STATUS_MIN = 300
_REDIRECT_STATUS_MAX = 400
_GL_BY_LANG = {"en": "us", "zh": "cn", "pt": "br", "ja": "jp", "ko": "kr"}
_WEB_ROW_SELECTOR = "div.tF2Cxc:not(:has(div.tF2Cxc))"
_VIDEO_ROW_CLASS = "PmEWq"
_VIDEO_ROW_SELECTOR = f"div.{_VIDEO_ROW_CLASS}"
_BROAD_TITLE_SELECTOR = "div[data-hveid][data-ved] a h3"
_TITLE_LINK_SELECTOR = "a:has(h3)"
_ORGANIC_SNIPPET_SELECTORS = ("div.VwiC3b", "div[data-sncf='1']", "div.after-title")
_VIDEO_SNIPPET_SELECTORS = ("div.ITZIwc",)
_CITE_SELECTOR = "cite"
_SITE_NAME_SELECTOR = "span.VuuXrf"
_AD_MARKER_ATTRIBUTE = "data-text-ad"
_AD_MARKER_SELECTOR = f"[{_AD_MARKER_ATTRIBUTE}]"
_ROW_LINK_SELECTOR = "a[href]"
_GOOGLE_REDIRECT_PATHS = ("/url", "/goto")
_GOOGLE_AD_PATHS = ("/aclk", "/pagead/aclk")
_AD_CLICK_HOSTS = ("googleadservices.com", "www.googleadservices.com")
_ORGANIC = "organic"
_VIDEO = "video"


def build_google_url(query: str, lang: str | None = None) -> str:
    if not query:
        raise ValueError("empty query")
    lang_code = normalize_lang(lang)
    params: list[tuple[str, str]] = []
    if gl := _GL_BY_LANG.get(lang_code or ""):
        params.append(("gl", gl))
    if lang_code is not None:
        params.append(("hl", lang_code))
    params.extend(
        [("ie", "UTF-8"), ("oq", query), ("pws", "0"), ("q", query), ("sourceid", "chrome")]
    )
    return f"{GOOGLE_SEARCH_URL}?{urlencode(params)}"


def parse_google_html(html: str, search_url: str) -> list[SearchResult]:
    soup = BeautifulSoup(html, "html.parser")
    results: list[SearchResult] = []
    for row in _result_rows(soup, search_url):
        result = _parse_row(row, search_url)
        if result is None:
            continue
        results.append(result)
        if len(results) >= DEFAULT_RESULT_LIMIT:
            break
    return [replace(item, rank=rank) for rank, item in enumerate(results, start=1)]


def is_opaque_google_redirect(url: str) -> bool:
    return (
        is_absolute_http_url(url) and _is_google_redirect_url(url) and _redirect_target(url) is None
    )


async def resolve_google_result_urls(
    context: Any, results: list[SearchResult]
) -> ResultUrlResolution:
    locations: list[str | None] = [None] * len(results)
    warning: str | None = None
    stopped = False
    for index, item in enumerate(results):
        if stopped or not is_opaque_google_redirect(item.url):
            continue
        try:
            location = await _request_redirect_location(context, item.url)
        except Exception as exc:  # noqa: BLE001
            warning = str(exc)
            break
        if location is None:
            stopped = True
            continue
        locations[index] = location

    kept: list[SearchResult] = []
    for item, location in zip(results, locations):
        if not is_opaque_google_redirect(item.url):
            kept.append(item)
        elif location is not None:
            kept.append(replace(item, url=location))
    return ResultUrlResolution(results=kept, warning=warning)


async def _request_redirect_location(context: Any, url: str) -> str | None:
    for attempt in range(_OPAQUE_LINK_REQUEST_ATTEMPTS):
        try:
            response = await context.request.get(
                url, max_redirects=0, timeout=OPAQUE_LINK_REQUEST_TIMEOUT_MS
            )
        except (TimeoutError, OSError, PlaywrightError):
            location = None
        else:
            location = _redirect_location(response)
        if location is not None:
            return location
        if attempt + 1 < _OPAQUE_LINK_REQUEST_ATTEMPTS:
            await asyncio.sleep(OPAQUE_LINK_RETRY_DELAY_SEC)
    return None


def _redirect_location(response: Any) -> str | None:
    if not _REDIRECT_STATUS_MIN <= response.status < _REDIRECT_STATUS_MAX:
        return None
    location = next(
        (value for name, value in response.headers.items() if name.lower() == "location"), None
    )
    return location if location is not None and is_absolute_http_url(location) else None


def _result_rows(soup: BeautifulSoup, search_url: str) -> list[Tag]:
    rows = soup.select(f"{_WEB_ROW_SELECTOR}, {_VIDEO_ROW_SELECTOR}")
    organic_rows = [row for row in rows if not _is_ad_row(row, search_url)]
    if organic_rows:
        return organic_rows
    return [
        row
        for row in _broad_rows(soup)
        if not _is_ad_row(row, search_url) and not _has_ad_ancestor(row)
    ]


def _broad_rows(soup: BeautifulSoup) -> list[Tag]:
    rows: list[Tag] = []
    for heading in soup.select(_BROAD_TITLE_SELECTOR):
        link = heading.find_parent("a")
        row = (
            link.find_parent("div", attrs={"data-hveid": True, "data-ved": True})
            if link is not None
            else None
        )
        if row is not None and all(row is not existing for existing in rows):
            rows.append(row)
    return rows


def _is_ad_row(row: Tag, search_url: str) -> bool:
    return (
        row.has_attr(_AD_MARKER_ATTRIBUTE)
        or row.select_one(_AD_MARKER_SELECTOR) is not None
        or _has_ad_click_link(row, search_url)
    )


def _has_ad_ancestor(row: Tag) -> bool:
    for ancestor in row.parents:
        if not isinstance(ancestor, Tag):
            return False
        if ancestor.has_attr(_AD_MARKER_ATTRIBUTE):
            return True
    return False


def _has_ad_click_link(element: Tag, search_url: str) -> bool:
    for link in element.select(_ROW_LINK_SELECTOR):
        url = join_url(search_url, str(link.get("href", "")))
        if url is not None and _is_ad_click(url):
            return True
    return False


def _parse_row(row: Tag, search_url: str) -> SearchResult | None:
    link = row.select_one(_TITLE_LINK_SELECTOR)
    heading = link.find("h3") if link is not None else None
    href = link.get("href") if link is not None else None
    if heading is None or not isinstance(href, str) or not href or href.startswith("#"):
        return None
    absolute = join_url(search_url, href)
    if absolute is None or not is_absolute_http_url(absolute):
        return None

    result_type = _VIDEO if _VIDEO_ROW_CLASS in (row.get("class") or []) else _ORGANIC
    snippet_selectors = (
        _VIDEO_SNIPPET_SELECTORS if result_type == _VIDEO else _ORGANIC_SNIPPET_SELECTORS
    )
    return SearchResult(
        rank=0,
        title=normalize_whitespace(heading.get_text()),
        url=_result_url(href, absolute),
        snippet=_row_snippet(row, snippet_selectors),
        type=result_type,
        display_url=display_url_for_href(
            href,
            search_url,
            cite=first_text(row, _CITE_SELECTOR),
            site_name=first_text(row, _SITE_NAME_SELECTOR),
        ),
    )


def _row_snippet(row: Tag, selectors: tuple[str, ...]) -> str:
    for selector in selectors:
        snippet = first_text(row, selector)
        if snippet:
            return snippet
    return ""


def _result_url(href: str, absolute: str) -> str:
    if not _is_google_redirect_href(href, absolute):
        return absolute
    return _redirect_target(absolute) or absolute


def _redirect_target(url: str) -> str | None:
    values = query_values(url, GOOGLE_REDIRECT_PARAMS)
    return next((value for value in values if is_absolute_http_url(value)), None)


def _is_google_redirect_href(href: str, absolute: str) -> bool:
    if normalized_path(absolute) not in _GOOGLE_REDIRECT_PATHS:
        return False
    if is_absolute_http_url(href) or href.startswith("//"):
        return is_google_host(url_host(absolute))
    return not _has_scheme(href)


def _has_scheme(href: str) -> bool:
    parts = split_url(href)
    return parts is not None and bool(parts.scheme)


def _is_google_redirect_url(url: str) -> bool:
    return normalized_path(url) in _GOOGLE_REDIRECT_PATHS and is_google_host(url_host(url))


def _is_ad_click(url: str) -> bool:
    path = normalized_path(url)
    if path not in _GOOGLE_AD_PATHS:
        return False
    host = url_host(url)
    return is_google_host(host) or (path == "/pagead/aclk" and host in _AD_CLICK_HOSTS)
