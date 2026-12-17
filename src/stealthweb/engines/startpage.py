from urllib.parse import urlencode

from stealthweb.engines.common import (
    STARTPAGE_LANGUAGE_BY_LANG,
    SearchHtml,
    SearchResult,
    normalize_lang,
    parse_direct_results,
)

_SEARCH_URL = "https://www.startpage.com/sp/search"
_ROW = ".w-gl .result"
_TITLE = "a.result-title.result-link"
STARTPAGE_READY_SELECTORS = (f"{_ROW} {_TITLE}",)


def build_startpage_url(query: str, lang: str | None = None) -> str:
    if not query:
        raise ValueError("empty query")

    params = {"query": query}
    language = STARTPAGE_LANGUAGE_BY_LANG.get(normalize_lang(lang) or "")
    if language:
        params["language"] = language
    return f"{_SEARCH_URL}?{urlencode(params)}"


def parse_startpage_html(
    html: str | SearchHtml, search_url: str = _SEARCH_URL
) -> list[SearchResult]:
    return parse_direct_results(
        html, search_url, row_selector=_ROW, title_selector=_TITLE, snippet_selector="p.description"
    )
