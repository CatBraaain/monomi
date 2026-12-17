from urllib.parse import urlencode

from stealthweb.engines.common import (
    STARTPAGE_LANGUAGE_BY_LANG,
    SearchHtml,
    SearchResult,
    normalize_lang,
    parse_direct_results,
)

_SEARCH_URL = "https://search.brave.com/search"
_ROW = ".snippet[data-type='web']"
_TITLE = "a .search-snippet-title"
BRAVE_READY_SELECTORS = (f"{_ROW} {_TITLE}",)


def build_brave_url(query: str, lang: str | None = None) -> str:
    if not query:
        raise ValueError("empty query")

    code = normalize_lang(lang)
    if code and code in STARTPAGE_LANGUAGE_BY_LANG:
        query = f"{query} lang:{code}"
    return f"{_SEARCH_URL}?{urlencode({'q': query})}"


def parse_brave_html(html: str | SearchHtml, search_url: str = _SEARCH_URL) -> list[SearchResult]:
    return parse_direct_results(
        html,
        search_url,
        row_selector=_ROW,
        title_selector=_TITLE,
        snippet_selector=".generic-snippet .content",
    )
