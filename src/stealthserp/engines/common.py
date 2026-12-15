# This file ports shared search-engine parsing helpers from openserp
# (https://github.com/karust/openserp) at commit 0f9eefd2691b47e5e77a8251aa8256b36ce869b2.
# openserp is Copyright (c) 2023 Rustem Kamalov and is distributed under the MIT License.

import re
from collections.abc import Sequence
from dataclasses import InitVar, dataclass, replace
from typing import Literal
from urllib.parse import SplitResult, parse_qs, unquote, urljoin, urlsplit

import idna
from bs4 import Tag

from stealthserp.engines.icann_tlds import ICANN_TLDS

EngineName = Literal["google", "duckduckgo", "bing"]

DEFAULT_RESULT_LIMIT = 10
BING_PLAYER_PATH = "/videos/riverview/relatedvideo"
BING_CLICK_PATH = "/ck/a"
GOOGLE_REDIRECT_PARAMS = ("url", "q", "adurl")

_GOOGLE_HOST_RE = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)*google\.(?:com|cat|[a-z]{2}|(?:co|com)\.[a-z]{2})$"
)
_MAX_DISPLAY_URL_BYTES = 60
_BRAND_DOMAINS = {
    "reddit": "reddit.com",
    "youtube": "youtube.com",
    "linkedin": "linkedin.com",
    "facebook": "facebook.com",
    "instagram": "instagram.com",
    "x (formerly twitter)": "x.com",
    "quora": "quora.com",
    "medium": "medium.com",
    "github": "github.com",
    "wikipedia": "wikipedia.org",
    "tiktok": "tiktok.com",
    "pinterest": "pinterest.com",
    "amazon": "amazon.com",
    "stack overflow": "stackoverflow.com",
}

_MALFORMED_PERCENT_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_HTTP_SCHEMES = frozenset({"http", "https"})


@dataclass(frozen=True)
class SearchResult:
    rank: int
    title: str
    url: str
    snippet: str = ""
    type: Literal["organic", "video"] | None = "organic"
    display_url: str | None = None
    cite: InitVar[str] = ""
    source_name: InitVar[str] = ""
    original_href: InitVar[str] = ""

    def __post_init__(self, cite: str, source_name: str, original_href: str) -> None:
        if self.display_url is not None:
            return
        display = _result_display_url(original_href or self.url, cite, source_name)
        object.__setattr__(self, "display_url", display)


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
        deduplicated.append(replace(item, rank=len(deduplicated) + 1))
        if len(deduplicated) >= limit:
            break
    return deduplicated


def is_google_host(hostname: str) -> bool:
    return _GOOGLE_HOST_RE.match(hostname) is not None


def is_bing_host(hostname: str) -> bool:
    host = hostname.lower().removesuffix(".")
    return host == "bing.com" or host.endswith(".bing.com")


def _result_display_url(href: str, cite: str, source_name: str) -> str:
    link = _split_url(href)
    if link is None:
        return _attribution_display_url(cite, source_name)
    if not _is_google_wrapper(link):
        if not link.scheme and not cite:
            return ""
        return _usable_display_url(link) or _attribution_display_url(cite, source_name)

    query = parse_qs(link.query, keep_blank_values=True)
    for key in GOOGLE_REDIRECT_PARAMS:
        targets = query.get(key)
        if not targets:
            continue
        candidate = parse_url(targets[0].strip())
        if candidate is None or _is_google_wrapper(candidate):
            continue
        if display := _usable_display_url(candidate):
            return display
    return _attribution_display_url(cite, source_name)


def _usable_display_url(parsed: SplitResult) -> str:
    if not is_http_scheme(parsed.scheme) or not has_valid_hostname(parsed):
        return ""
    host = parsed.hostname or ""
    path = decode_url_path(parsed.path)
    if path is None:
        return ""
    if is_bing_host(host) and path in {BING_CLICK_PATH, BING_PLAYER_PATH}:
        return ""
    return _build_display_url(host.removeprefix("www."), path)


def _is_google_wrapper(parsed: SplitResult) -> bool:
    host = (parsed.hostname or "").removesuffix(".")
    google_path = (decode_url_path(parsed.path) or "").lower().removesuffix("/")
    if host in {"googleadservices.com", "www.googleadservices.com"}:
        return google_path == "/pagead/aclk"
    if google_path not in {"/url", "/goto", "/aclk", "/pagead/aclk"}:
        return False
    if not host:
        return True
    # Unlike openserp (core/wrapped_url.go:137), we match only some multi-label suffixes.
    label, _, suffix = host.removeprefix("www.").partition(".")
    if label != "google":
        return False
    if "." not in suffix:
        return suffix in ICANN_TLDS
    return re.fullmatch(r"(?:co|com)\.[a-z]{2}", suffix) is not None


def _build_display_url(domain: str, path: str) -> str:
    parts = [part for part in path.split("/") if part]
    if not parts:
        return domain
    breadcrumb = " › ".join([domain, *parts])
    encoded = breadcrumb.encode("utf-8")
    if len(encoded) > _MAX_DISPLAY_URL_BYTES:
        return encoded[: _MAX_DISPLAY_URL_BYTES - 1].decode("utf-8", errors="ignore") + "…"
    return breadcrumb


def _attribution_display_url(cite: str, source_name: str) -> str:
    head, separator, tail = normalize_whitespace(cite).partition("›")
    cite_domain = _attribution_domain(head.partition(" ")[0])
    domain = cite_domain or _source_domain(source_name)
    if not domain:
        return ""
    if separator:
        crumbs = [part.strip() for part in tail.split("›") if part.strip()]
        return " › ".join([domain, *crumbs])
    if not cite_domain:
        return domain
    parsed = parse_url(_attribution_url(head))
    return _build_display_url(domain, unquote(parsed.path)) if parsed else domain


def _source_domain(source_name: str) -> str:
    name = normalize_whitespace(source_name.partition("·")[0]).lower()
    if "." in name and " " not in name and "/" not in name:
        return _attribution_domain(name)
    return _BRAND_DOMAINS.get(name, "")


def _attribution_url(text: str) -> str:
    if "://" in text:
        return text
    return "https://" + text.removeprefix("//")


def _attribution_domain(text: str) -> str:
    parsed = parse_url(_attribution_url(text))
    if not parsed or not parsed.hostname or parsed.username is not None:
        return ""
    if not is_http_scheme(parsed.scheme) or decode_url_path(parsed.path) is None:
        return ""
    try:
        host = idna.encode(parsed.hostname, uts46=True).decode("ascii").removesuffix(".")
    except idna.IDNAError:
        return ""
    if "." not in host or host.rsplit(".", 1)[1] not in ICANN_TLDS:
        return ""
    return host.removeprefix("www.")


def decode_url_path(pathname: str) -> str | None:
    if _MALFORMED_PERCENT_RE.search(pathname) is not None:
        return None
    try:
        return unquote(pathname, encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        return None


def parse_url(href: str, base: str | None = None) -> SplitResult | None:
    parsed = _split_url(href, base)
    return parsed if parsed and parsed.scheme else None


def _split_url(href: str, base: str | None = None) -> SplitResult | None:
    try:
        target = urljoin(base, href) if base is not None else href
        parsed = urlsplit(target)
        _ = parsed.port
    except ValueError:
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
