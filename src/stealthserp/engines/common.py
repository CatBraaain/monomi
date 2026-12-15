# This file ports shared search-engine parsing helpers from openserp
# (https://github.com/karust/openserp) at commit 0f9eefd2691b47e5e77a8251aa8256b36ce869b2.
# openserp is Copyright (c) 2023 Rustem Kamalov and is distributed under the MIT License.

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from urllib.parse import SplitResult, parse_qs, unquote, urljoin, urlsplit

from bs4 import Tag

EngineName = Literal["google", "duck", "bing"]

DEFAULT_RESULT_LIMIT = 10

_MALFORMED_PERCENT_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_HTTP_SCHEMES = frozenset({"http", "https"})


@dataclass(frozen=True)
class SearchResult:
    rank: int
    title: str
    url: str
    snippet: str = ""


@dataclass(frozen=True)
class ResultUrlResolution:
    results: list[SearchResult]
    warning: str | None


def normalize_whitespace(text: str) -> str:
    return " ".join(text.split())


def normalize_lang(lang: str | None) -> str | None:
    if lang is None:
        return None
    return lang.lower()


def deduplicate_and_limit(
    results: Sequence[SearchResult],
    limit: int = DEFAULT_RESULT_LIMIT,
) -> list[SearchResult]:
    if limit <= 0:
        return []

    seen_urls: set[str] = set()
    deduplicated: list[SearchResult] = []
    for item in results:
        if item.url in seen_urls:
            continue
        seen_urls.add(item.url)
        deduplicated.append(
            SearchResult(
                rank=len(deduplicated) + 1,
                title=item.title,
                url=item.url,
                snippet=item.snippet,
            )
        )
        if len(deduplicated) >= limit:
            break
    return deduplicated


def decode_url_path(pathname: str) -> str | None:
    if _MALFORMED_PERCENT_RE.search(pathname) is not None:
        return None
    try:
        return unquote(pathname, encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        return None


def parse_url(href: str, base: str | None = None) -> SplitResult | None:
    try:
        target = urljoin(base, href) if base is not None else href
        parsed = urlsplit(target)
        _ = parsed.port
    except ValueError:
        return None
    if not parsed.scheme:
        return None
    return parsed


def is_http_scheme(scheme: str) -> bool:
    return scheme.lower() in _HTTP_SCHEMES


def has_valid_hostname(parsed: SplitResult) -> bool:
    hostname = parsed.hostname
    if not hostname:
        return False
    return not any(char.isspace() for char in hostname)


def first_query_param(query_string: str, name: str) -> str | None:
    values = parse_qs(query_string, keep_blank_values=True).get(name)
    if not values:
        return None
    return values[0]


def get_tag_attr(tag: Tag, attr_name: str) -> str:
    value = tag.get(attr_name)
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return " ".join(value)
