import base64
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from typing import Literal
from urllib.parse import SplitResult, parse_qs, unquote, unquote_to_bytes, urljoin, urlsplit

import idna
from bs4 import BeautifulSoup
from bs4.element import Tag

ResultType = Literal["organic", "video"]
EngineName = Literal["google", "startpage", "duckduckgo", "bing", "brave"]

DEFAULT_RESULT_LIMIT = 10
DISPLAY_URL_MAX_BYTES = 60
STARTPAGE_LANGUAGE_BY_LANG = {
    "en": "english",
    "de": "deutsch",
    "fr": "francais",
    "es": "espanol",
    "it": "italiano",
    "nl": "nederlands",
    "pt": "portugues",
    "ru": "russian",
    "pl": "polski",
    "cs": "czech",
    "sk": "slovak",
    "hu": "hungarian",
    "ro": "romanian",
    "da": "dansk",
    "sv": "svenska",
    "no": "norsk",
    "fi": "suomi",
    "tr": "turkce",
    "el": "greek",
    "he": "hebrew",
    "ar": "arabic",
    "zh": "jiantizhongwen",
    "ja": "nihongo",
    "ko": "hangul",
}

_WHITESPACE_RE = re.compile(r"\s+")
_HOSTNAME_RE = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)
_TRAILING_PORT_RE = re.compile(r":\d+$")
_PERCENT_ESCAPE_RE = re.compile(r"(?:%[0-9A-Fa-f]{2}|[^%])*")
_DISPLAY_URL_SEPARATOR = "›"
_DISPLAY_URL_JOINER = " › "
_SITE_NAME_LABEL_SEPARATOR = "·"
_DISPLAY_URL_ELLIPSIS = "…"
_DISPLAY_URL_TRUNCATE_BYTES = DISPLAY_URL_MAX_BYTES - 1
_KNOWN_SITE_DOMAINS = {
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
_GOOGLE_HOST_PREFIXES = ("google.", "www.google.")
_GOOGLE_REDIRECT_PATHS = ("/url", "/goto", "/aclk", "/pagead/aclk")
GOOGLE_REDIRECT_PARAMS = ("url", "q", "adurl")
_DUCK_HOST = "duckduckgo.com"
_DUCK_REDIRECT_PATH = "/l"
_BING_HOST = "bing.com"
_BING_ORIGIN = "https://www.bing.com/"
_BING_CLICK_PATH = "/ck/a"
_BING_CLICK_TOKEN_PREFIX = "a1"
_BING_PLAYER_PATH_PREFIX = "/videos/riverview"
_BASE64_BLOCK_SIZE = 4
_GOOGLE = "google"
_DUCK = "duck"
_BING = "bing"
_HTTP_SCHEMES = ("http", "https")
_URL_START = ("http://", "https://", "//")


def normalize_whitespace(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def normalize_lang(lang: str | None) -> str | None:
    return lang.lower() if lang is not None else None


def first_text(element: Tag, selector: str) -> str:
    match = element.select_one(selector)
    return normalize_whitespace(match.get_text()) if match is not None else ""


@dataclass(frozen=True)
class SearchHtml:
    source: str

    @cached_property
    def soup(self) -> BeautifulSoup:
        return BeautifulSoup(self.source, "html.parser")


def as_search_html(html: str | SearchHtml) -> SearchHtml:
    return html if isinstance(html, SearchHtml) else SearchHtml(html)


@dataclass(frozen=True)
class SearchResult:
    rank: int
    title: str = ""
    url: str = ""
    snippet: str = ""
    type: ResultType | None = "organic"
    display_url: str | None = None
    engines: tuple[EngineName, ...] = ()

    def __post_init__(self) -> None:
        if self.display_url is None:
            object.__setattr__(self, "display_url", format_display_url(self.url))


@dataclass(frozen=True)
class ResultUrlResolution:
    results: list[SearchResult]
    warning: str | None = None


def deduplicate_and_limit(
    results: Sequence[SearchResult], limit: int = DEFAULT_RESULT_LIMIT
) -> list[SearchResult]:
    if limit <= 0:
        return []
    seen_urls: set[str] = set()
    unique: list[SearchResult] = []
    for item in results:
        if item.url in seen_urls:
            continue
        seen_urls.add(item.url)
        unique.append(item)
        if len(unique) >= limit:
            break
    return [replace(item, rank=rank) for rank, item in enumerate(unique, start=1)]


def parse_direct_results(
    html: str | SearchHtml,
    search_url: str,
    *,
    row_selector: str,
    title_selector: str,
    snippet_selector: str,
) -> list[SearchResult]:
    soup = as_search_html(html).soup
    results: list[SearchResult] = []
    for row in soup.select(row_selector):
        title = row.select_one(title_selector)
        if title is None:
            continue
        link = title if title.name == "a" else title.find_parent("a")
        href = link.get("href") if link is not None else None
        if not isinstance(href, str):
            continue
        url = href.strip()
        if not is_absolute_http_url(url):
            continue
        if url_host(url) == "search.brave.com" and (normalized_path(url) or "").startswith("/go/"):
            continue

        display_url = display_url_for_href(url, search_url)
        if not display_url and is_search_redirect(url):
            continue
        results.append(
            SearchResult(
                rank=0,
                title=normalize_whitespace(title.get_text()),
                url=url,
                snippet=first_text(row, snippet_selector),
                display_url=display_url,
            )
        )
    return deduplicate_and_limit(results)


def decode_url_path(path: str) -> str | None:
    if not _PERCENT_ESCAPE_RE.fullmatch(path):
        return None
    try:
        return unquote_to_bytes(path).decode("utf-8")
    except UnicodeDecodeError:
        return None


def split_url(url: str) -> SplitResult | None:
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        return None
    return parts


def join_url(base: str, url: str) -> str | None:
    try:
        return urljoin(base, url)
    except ValueError:
        return None


def is_absolute_http_url(url: str) -> bool:
    parts = split_url(url)
    if parts is None or parts.scheme not in _HTTP_SCHEMES:
        return False
    hostname = parts.hostname or ""
    return bool(hostname) and not any(char.isspace() for char in hostname)


def url_host(url: str) -> str:
    parts = split_url(url)
    return (parts.hostname or "").rstrip(".") if parts is not None else ""


def normalized_path(url: str) -> str | None:
    parts = split_url(url)
    return _decoded_path(parts) if parts is not None else None


def is_google_host(host: str) -> bool:
    return host.rstrip(".").startswith(_GOOGLE_HOST_PREFIXES)


def is_duck_host(host: str) -> bool:
    host = host.rstrip(".")
    return host == _DUCK_HOST or host.endswith(f".{_DUCK_HOST}")


def is_bing_host(host: str) -> bool:
    host = host.rstrip(".")
    return host == _BING_HOST or host.endswith(f".{_BING_HOST}")


def is_search_redirect(url: str) -> bool:
    parts = split_url(url)
    return parts is not None and _redirect_kind(parts) is not None


def redirect_target(url: str) -> str | None:
    parts = split_url(url)
    if parts is None:
        return None
    kind = _redirect_kind(parts)
    if kind == _GOOGLE:
        candidates = _query_values(parts.query, GOOGLE_REDIRECT_PARAMS)
    elif kind == _DUCK:
        candidates = _query_values(parts.query, ("uddg",))
    elif kind == _BING:
        target = _bing_click_target(parts.query)
        candidates = [target] if target else []
    else:
        return None
    return next((candidate for candidate in candidates if is_display_destination(candidate)), None)


def query_values(url: str, keys: tuple[str, ...]) -> list[str]:
    parts = split_url(url)
    return _query_values(parts.query, keys) if parts is not None else []


def bing_click_target(url: str) -> str | None:
    parts = split_url(url)
    if parts is None or _redirect_kind(parts) != _BING:
        return None
    return _bing_click_target(parts.query) or None


def is_display_destination(url: str) -> bool:
    parts = split_url(url)
    if parts is None or not _is_http_destination(parts) or _redirect_kind(parts) is not None:
        return False
    path = _decoded_path(parts)
    return not (
        is_bing_host(parts.hostname or "")
        and path is not None
        and path.startswith(_BING_PLAYER_PATH_PREFIX)
    )


def format_display_url(url: str) -> str:
    parts = split_url(url)
    if parts is None or not _is_http_destination(parts):
        return ""
    host = _display_host(parts.hostname or "")
    if not host:
        return ""
    segments = [host, *_display_path_segments(parts.path)]
    return _truncate_display_url(
        _DISPLAY_URL_JOINER.join(segment for segment in segments if segment)
    )


def display_url_for_href(href: str, page_url: str, *, cite: str = "", site_name: str = "") -> str:
    resolved = join_url(page_url, href)
    if resolved is None:
        return ""
    if is_search_redirect(resolved):
        target = redirect_target(resolved)
        if target is not None:
            return format_display_url(target)
        return _display_url_from_labels(cite, site_name)
    if not is_absolute_http_url(href):
        return _display_url_from_labels(cite, site_name) if cite else ""
    if is_display_destination(href):
        return format_display_url(href)
    return _display_url_from_labels(cite, site_name)


def _redirect_kind(parts: SplitResult) -> str | None:
    path = _decoded_path(parts)
    if path is None:
        return None
    host = (parts.hostname or "").rstrip(".")
    if is_google_host(host) and path in _GOOGLE_REDIRECT_PATHS:
        return _GOOGLE
    if is_duck_host(host) and path == _DUCK_REDIRECT_PATH:
        return _DUCK
    if is_bing_host(host) and path == _BING_CLICK_PATH:
        return _BING
    return None


def _decoded_path(parts: SplitResult) -> str | None:
    decoded = decode_url_path(parts.path)
    return decoded.lower().rstrip("/") if decoded is not None else None


def _query_values(query: str, keys: tuple[str, ...]) -> list[str]:
    params = parse_qs(query)
    return [params[key][0] for key in keys if key in params]


def _bing_click_target(query: str) -> str:
    values = _query_values(query, ("u",))
    if not values or not values[0].startswith(_BING_CLICK_TOKEN_PREFIX):
        return ""
    token = values[0][len(_BING_CLICK_TOKEN_PREFIX) :].rstrip("=")
    if not token:
        return ""
    token += "=" * (-len(token) % _BASE64_BLOCK_SIZE)
    try:
        decoded = base64.b64decode(token, altchars=b"-_", validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return ""
    if not (decoded.startswith("/") or is_absolute_http_url(decoded)):
        return ""
    return join_url(_BING_ORIGIN, decoded) or ""


def _display_url_from_labels(cite: str, site_name: str) -> str:
    if cite:
        display = _cite_display_url(cite, site_name)
        if display:
            return display
    return _site_name_display_url(site_name)


def _cite_display_url(cite: str, site_name: str) -> str:
    if _DISPLAY_URL_SEPARATOR in cite:
        items = [normalize_whitespace(item) for item in cite.split(_DISPLAY_URL_SEPARATOR)]
        domain = _label_domain(items[0]) or _site_name_display_url(site_name)
        if not domain:
            return ""
        return _DISPLAY_URL_JOINER.join([domain, *[item for item in items[1:] if item]])
    parts = _label_url_parts(cite)
    if parts is not None:
        return format_display_url(parts.geturl())
    return _display_host(cite)


def _site_name_display_url(site_name: str) -> str:
    if not site_name:
        return ""
    label = normalize_whitespace(site_name.split(_SITE_NAME_LABEL_SEPARATOR)[0])
    known_domain = _KNOWN_SITE_DOMAINS.get(label.lower(), "")
    return known_domain or _display_host(label)


def _label_domain(label: str) -> str:
    parts = _label_url_parts(label)
    if parts is not None and _is_http_destination(parts):
        return _display_host(parts.hostname or "")
    return _display_host(label)


def _label_url_parts(label: str) -> SplitResult | None:
    if label.lower().startswith(_URL_START):
        return split_url(_with_scheme(label))
    if not any(separator in label for separator in "/?#"):
        return None
    return split_url(f"https://{label}")


def _display_host(label: str) -> str:
    host = _ascii_host(label.strip("[]").lower())
    if host.count(":") > 1:
        return host
    host = _TRAILING_PORT_RE.sub("", host.rstrip("."))
    if not _HOSTNAME_RE.fullmatch(host):
        return ""
    return host.removeprefix("www.")


def _ascii_host(host: str) -> str:
    if host.isascii():
        return host
    try:
        return idna.encode(host, uts46=True).decode("ascii")
    except UnicodeError:
        return host


def _with_scheme(url: str) -> str:
    if url.startswith("//"):
        return f"https:{url}"
    return url


def _display_path_segments(path: str) -> list[str]:
    return [segment for part in path.split("/") for segment in unquote(part).split("/") if segment]


def _truncate_display_url(display: str) -> str:
    encoded = display.encode("utf-8")
    if len(encoded) <= DISPLAY_URL_MAX_BYTES:
        return display
    return (
        encoded[:_DISPLAY_URL_TRUNCATE_BYTES].decode("utf-8", errors="ignore")
        + _DISPLAY_URL_ELLIPSIS
    )


def _is_http_destination(parts: SplitResult) -> bool:
    return (
        parts.scheme in _HTTP_SCHEMES
        and parts.hostname is not None
        and parts.username is None
        and parts.password is None
        and _display_host(parts.hostname) != ""
    )
