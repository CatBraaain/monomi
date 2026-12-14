# This file ports the Bing result parser and search URL builder from openserp
# (https://github.com/karust/openserp) at commit 0f9eefd2691b47e5e77a8251aa8256b36ce869b2.
# openserp is Copyright (c) 2023 Rustem Kamalov and is distributed under the MIT License.

import base64
import re
from datetime import date
from urllib.parse import SplitResult, parse_qs, urlencode, urlsplit

from bs4 import BeautifulSoup, NavigableString, PageElement, Tag

from stealthserp.engines.common import (
    SearchResult,
    decode_url_path,
    deduplicate_and_limit,
    first_query_param,
    get_tag_attr,
    has_valid_hostname,
    is_http_scheme,
    normalize_lang,
    normalize_whitespace,
    parse_url,
)

BING_READY_SELECTORS: tuple[str, ...] = ("#b_results > li.b_algo:not(.b_ad) h2 a",)

_DEFAULT_BING_URL = "https://www.bing.com/search"
_RESULT_ROW_SELECTOR = "#b_results > li.b_algo:not(.b_ad)"
_TITLE_SELECTOR = "h2 a"
_TITLE_FALLBACK_SELECTORS = ("h2", "a[aria-label]")
_DESC_SELECTORS = ("div.b_caption p", "div.b_caption div", "p")

_NO_RESULTS_MARKERS = ("there are no results for", "no results found for")
_BLOCK_BOUNDARY_TAGS = frozenset(
    {
        "p",
        "br",
        "li",
        "tr",
        "pre",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "blockquote",
    }
)
_SKIPPED_TEXT_TAGS = frozenset({"script", "style"})
_LEADING_ASCII_WHITESPACE_RE = re.compile(r"^[ \t\n\r\f\v]")
_TRAILING_ASCII_WHITESPACE_RE = re.compile(r"[ \t\n\r\f\v]$")
_INVISIBLE_FORMAT_CHARS_RE = re.compile(r"[\u00ad\u200b\u2060\ufeff]")

_BING_PLAYER_PATH = "/videos/riverview/relatedvideo"
_BING_CLICK_PATH = "/ck/a"
_BING_CLICK_TOKEN_PREFIX = "a1"
_RAW_BASE64URL_RE = re.compile(r"^[A-Za-z0-9_-]*$")
_DATE_OPERATOR_RE = re.compile(r"\b(after|before):(\d{4}-\d{2}-\d{2})\b", re.IGNORECASE | re.ASCII)
_UNIX_EPOCH_DATE = date(1970, 1, 1)

_BING_MKT_BY_LANG: dict[str, str] = {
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
    text, date_interval = _normalize_bing_query_text(query)
    if text == "":
        raise ValueError("empty query built")

    params: list[tuple[str, str]] = []
    if date_interval != "":
        params.append(("filters", _build_bing_date_filter(date_interval)))

    normalized_lang = normalize_lang(lang)
    if normalized_lang is not None:
        mkt = _BING_MKT_BY_LANG.get(normalized_lang)
        if mkt is not None:
            params.append(("mkt", mkt))

    params.append(("q", text))
    return f"{_DEFAULT_BING_URL}?{urlencode(params)}"


def parse_bing_html(html: str, search_url: str = _DEFAULT_BING_URL) -> list[SearchResult]:
    soup = BeautifulSoup(html, "html.parser")
    if _is_no_results_document(soup):
        return []

    results: list[SearchResult] = []
    for row in soup.select(_RESULT_ROW_SELECTOR):
        title_tag = row.select_one(_TITLE_SELECTOR)
        if title_tag is None:
            continue

        href = get_tag_attr(title_tag, "href").strip()
        if href == "" or href == "#" or href.startswith("javascript:"):
            continue

        title = _extract_bing_title(row, title_tag)
        if title == "":
            continue

        snippet = _extract_bing_snippet(row, title)
        results.append(
            SearchResult(
                rank=len(results) + 1,
                title=title,
                url=_unwrap_bing_result_url(href, search_url),
                snippet=snippet,
            )
        )

    return deduplicate_and_limit(results)


def _is_no_results_document(soup: BeautifulSoup) -> bool:
    chunks: list[str] = []
    _append_block_aware_text(soup, chunks)
    cleaned = _INVISIBLE_FORMAT_CHARS_RE.sub("", "".join(chunks))
    text = normalize_whitespace(cleaned).lower()
    return any(marker in text for marker in _NO_RESULTS_MARKERS)


def _append_block_aware_text(node: PageElement, chunks: list[str]) -> None:
    if type(node) is NavigableString:
        raw_text = str(node)
        normalized = normalize_whitespace(raw_text)
        if normalized == "":
            return
        leading_space = " " if _LEADING_ASCII_WHITESPACE_RE.search(raw_text) else ""
        trailing_space = " " if _TRAILING_ASCII_WHITESPACE_RE.search(raw_text) else ""
        chunks.extend((leading_space, normalized, trailing_space))
        return

    if not isinstance(node, Tag) or node.name in _SKIPPED_TEXT_TAGS:
        return

    is_block = node.name in _BLOCK_BOUNDARY_TAGS
    if is_block:
        chunks.append(" ")
    for child in node.children:
        _append_block_aware_text(child, chunks)
    if is_block:
        chunks.append(" ")


def _extract_bing_title(row: Tag, title_tag: Tag) -> str:
    attribute_title = _first_non_empty_attr(title_tag, "aria-label", "title")
    if attribute_title != "":
        return attribute_title

    text_title = normalize_whitespace(title_tag.get_text())
    if text_title != "":
        return text_title

    for selector in _TITLE_FALLBACK_SELECTORS:
        tag = row.select_one(selector)
        if tag is None:
            continue
        fallback_text = normalize_whitespace(tag.get_text())
        if fallback_text != "":
            return fallback_text
        fallback_attr = _first_non_empty_attr(tag, "aria-label", "title")
        if fallback_attr != "":
            return fallback_attr
    return ""


def _extract_bing_snippet(row: Tag, title: str) -> str:
    for selector in _DESC_SELECTORS:
        tag = row.select_one(selector)
        if tag is None:
            continue
        text = normalize_whitespace(tag.get_text())
        if text != "":
            return text
    return normalize_whitespace(row.get_text().replace(title, "", 1))


def _first_non_empty_attr(tag: Tag, *attr_names: str) -> str:
    for attr_name in attr_names:
        raw_value = get_tag_attr(tag, attr_name)
        normalized = normalize_whitespace(raw_value)
        if normalized != "":
            return normalized
    return ""


def _unwrap_bing_result_url(href: str, search_url: str) -> str:
    wrapper = parse_url(href) or parse_url(href, search_url)
    if wrapper is None:
        return href
    if not _is_bing_click_url(wrapper):
        return _bing_player_url(urlsplit(href)) or href

    token = first_query_param(wrapper.query, "u") or ""
    if not token.startswith(_BING_CLICK_TOKEN_PREFIX):
        return href

    encoded = token[len(_BING_CLICK_TOKEN_PREFIX) :].rstrip("=")
    if _RAW_BASE64URL_RE.fullmatch(encoded) is None or len(encoded) % 4 == 1:
        return href

    padded = encoded + ("=" * ((4 - len(encoded) % 4) % 4))
    try:
        publisher = (
            base64.urlsafe_b64decode(padded.encode("ascii"))
            .decode("utf-8", errors="replace")
            .strip()
        )
        target = urlsplit(publisher)
        _ = target.port
    except ValueError:
        return href

    if decode_url_path(target.path) == _BING_PLAYER_PATH and (
        not target.netloc or _is_bing_host(target.hostname or "")
    ):
        return _bing_player_url(target, urlsplit(href).hostname or "www.bing.com") or href
    if not is_http_scheme(target.scheme) or not has_valid_hostname(target):
        return href
    return publisher


def _bing_player_url(target: SplitResult, fallback_host: str = "") -> str | None:
    if decode_url_path(target.path) != _BING_PLAYER_PATH or target.username is not None:
        return None
    if target.scheme and not is_http_scheme(target.scheme):
        return None
    if not target.scheme and not target.netloc:
        target = target._replace(netloc=fallback_host)
    if not _is_bing_host(target.hostname or ""):
        return None

    query = parse_qs(target.query, keep_blank_values=True)
    if not query.get("mid", [""])[0]:
        return None
    query.pop("msockid", None)
    encoded = urlencode(sorted(query.items()), doseq=True)
    return target._replace(scheme=target.scheme or "https", query=encoded).geturl()


def _is_bing_click_url(parsed: SplitResult) -> bool:
    decoded_path = decode_url_path(parsed.path)
    if decoded_path != _BING_CLICK_PATH:
        return False
    hostname = parsed.hostname
    return not hostname or _is_bing_host(hostname)


def _is_bing_host(hostname: str) -> bool:
    host = hostname.lower().removesuffix(".")
    return host == "bing.com" or host.endswith(".bing.com")


def _normalize_bing_query_text(query: str) -> tuple[str, str]:
    matches = list(_DATE_OPERATOR_RE.finditer(query))
    if not matches:
        return query, ""

    after = ""
    before = ""
    for match in matches:
        compact_date = match.group(2).replace("-", "")
        if match.group(1).lower() == "after":
            after = compact_date
        else:
            before = compact_date

    cleaned = normalize_whitespace(_DATE_OPERATOR_RE.sub("", query))
    if after == "" or before == "":
        return cleaned, ""
    return cleaned, f"{after}..{before}"


def _build_bing_date_filter(date_interval: str) -> str:
    parts = date_interval.split("..")
    if len(parts) != 2:
        raise ValueError("incorrect date interval provided, expected format: YYYYMMDD..YYYYMMDD")
    start_day = _utc_day_number(parts[0])
    end_day = _utc_day_number(parts[1])
    if start_day > end_day:
        raise ValueError("start date must not be after end date")
    return f'ex1:"ez5_{start_day}_{end_day}"'


def _utc_day_number(date_text: str) -> int:
    if len(date_text) != 8 or not date_text.isdigit():
        raise ValueError("invalid date format, expected YYYYMMDD")
    year = int(date_text[0:4])
    month = int(date_text[4:6])
    day = int(date_text[6:8])
    try:
        parsed_date = date(year, month, day)
    except ValueError as exc:
        raise ValueError("invalid date format, expected YYYYMMDD") from exc
    return (parsed_date - _UNIX_EPOCH_DATE).days
