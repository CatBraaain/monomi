import re
from datetime import date
from urllib.parse import urlencode

from bs4.element import Tag

from stealthweb.engines.common import (
    SearchHtml,
    SearchResult,
    as_search_html,
    bing_click_target,
    deduplicate_and_limit,
    display_url_for_href,
    first_text,
    is_absolute_http_url,
    join_url,
    normalize_lang,
    normalize_whitespace,
)

BING_SEARCH_URL = "https://www.bing.com/search"
BING_READY_SELECTORS: tuple[str, ...] = ("#b_results > li.b_algo:not(.b_ad) h2 a",)
_ROW_SELECTOR = "#b_results > li.b_algo:not(.b_ad)"
_TITLE_LINK_SELECTOR = "h2 a"
_TITLE_ATTRIBUTES = ("aria-label", "title")
_CAPTION_SELECTORS = (".b_caption p", ".b_caption")
_PARAGRAPH_TAG = "p"
_DIRECT_BLOCK_TAG = "div"
_SOURCE_BLOCK_CLASS = "b_tpcn"
_SOURCE_TAGS = ("h2", "cite")
_CITE_SELECTOR = "cite"
_DATE_OPERATOR_RE = re.compile(r"\b(after|before):(\d{4}-\d{2}-\d{2})\b", re.IGNORECASE | re.ASCII)
_DATE_EPOCH = date(1970, 1, 1)
_MKT_BY_LANG = {
    "en": "en-US",
    "de": "de-DE",
    "ru": "ru-RU",
    "fr": "fr-FR",
    "es": "es-ES",
    "it": "it-IT",
    "pt": "pt-BR",
    "zh": "zh-CN",
    "ja": "ja-JP",
    "ko": "ko-KR",
    "nl": "nl-NL",
    "pl": "pl-PL",
    "tr": "tr-TR",
    "ar": "ar-SA",
}


def build_bing_url(query: str, lang: str | None = None) -> str:
    if not query:
        raise ValueError("empty query built")
    clean_query, after_text, before_text = _extract_date_operators(query)
    if not clean_query:
        raise ValueError("empty query built")
    params: list[tuple[str, str]] = []
    if mkt := _MKT_BY_LANG.get(normalize_lang(lang) or ""):
        params.append(("mkt", mkt))
    date_filter = _date_range_filter(after_text, before_text)
    if date_filter is not None:
        params.append(("filters", date_filter))
    params.append(("q", clean_query))
    return f"{BING_SEARCH_URL}?{urlencode(params)}"


def parse_bing_html(
    html: str | SearchHtml, search_url: str = BING_SEARCH_URL
) -> list[SearchResult]:
    soup = as_search_html(html).soup
    results: list[SearchResult] = []
    for row in soup.select(_ROW_SELECTOR):
        result = _parse_row(row, search_url)
        if result is not None:
            results.append(result)
    return deduplicate_and_limit(results)


def _extract_date_operators(query: str) -> tuple[str, str | None, str | None]:
    after_text: str | None = None
    before_text: str | None = None
    remaining: list[str] = []
    cursor = 0
    for match in _DATE_OPERATOR_RE.finditer(query):
        if match.group(1).lower() == "after":
            after_text = match.group(2)
        else:
            before_text = match.group(2)
        remaining.append(query[cursor : match.start()])
        cursor = match.end()
    if not remaining:
        return query, None, None
    remaining.append(query[cursor:])
    return " ".join("".join(remaining).split()), after_text, before_text


def _date_range_filter(after_text: str | None, before_text: str | None) -> str | None:
    after_date = _parse_date(after_text)
    before_date = _parse_date(before_text)
    if after_text is not None and before_text is not None:
        if after_date is None or before_date is None:
            raise ValueError("invalid date format")
        if after_date > before_date:
            raise ValueError("start date must not be after end date")
    if after_date is None or before_date is None:
        return None
    after_days = (after_date - _DATE_EPOCH).days
    before_days = (before_date - _DATE_EPOCH).days
    return f'ex1:"ez5_{after_days}_{before_days}"'


def _parse_date(text: str | None) -> date | None:
    if text is None:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _parse_row(row: Tag, search_url: str) -> SearchResult | None:
    link = row.select_one(_TITLE_LINK_SELECTOR)
    href = link.get("href") if link is not None else None
    title = _link_title(link) if link is not None else ""
    if not isinstance(href, str) or not href or href.startswith("#") or not title:
        return None
    resolved = join_url(search_url, href)
    if resolved is None or not is_absolute_http_url(resolved):
        return None
    return SearchResult(
        rank=0,
        title=title,
        url=bing_click_target(resolved) or resolved,
        snippet=_row_snippet(row),
        display_url=display_url_for_href(href, search_url, cite=first_text(row, _CITE_SELECTOR)),
    )


def _link_title(link: Tag) -> str:
    for attribute in _TITLE_ATTRIBUTES:
        value = link.get(attribute)
        if isinstance(value, str) and (title := normalize_whitespace(value)):
            return title
    text = normalize_whitespace(link.get_text())
    if text:
        return text
    heading = link.find_parent("h2")
    return normalize_whitespace(heading.get_text()) if heading is not None else ""


def _row_snippet(row: Tag) -> str:
    for selector in _CAPTION_SELECTORS:
        snippet = first_text(row, selector)
        if snippet:
            return snippet
    for paragraph in row.find_all(_PARAGRAPH_TAG):
        if _is_source_block(paragraph):
            continue
        snippet = normalize_whitespace(paragraph.get_text())
        if snippet:
            return snippet
    for block in row.find_all(_DIRECT_BLOCK_TAG, recursive=False):
        if _is_source_block(block):
            continue
        snippet = normalize_whitespace(block.get_text())
        if snippet:
            return snippet
    return ""


def _is_source_block(element: Tag) -> bool:
    is_source_tag = element.name in _SOURCE_TAGS or _SOURCE_BLOCK_CLASS in (
        element.get("class") or []
    )
    holds_citation = element.name != "cite" and element.select_one("cite") is not None
    inside_source = element.find_parent(_SOURCE_TAGS) is not None or (
        element.find_parent("div", class_=_SOURCE_BLOCK_CLASS) is not None
    )
    return is_source_tag or holds_citation or inside_source
