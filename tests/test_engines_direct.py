import pytest
from bs4 import BeautifulSoup

from stealthweb.engines import EngineName, SearchResult, get_engine


@pytest.mark.parametrize(
    ("code", "language"),
    [
        ("en", "english"),
        ("de", "deutsch"),
        ("fr", "francais"),
        ("es", "espanol"),
        ("it", "italiano"),
        ("nl", "nederlands"),
        ("pt", "portugues"),
        ("ru", "russian"),
        ("pl", "polski"),
        ("cs", "czech"),
        ("sk", "slovak"),
        ("hu", "hungarian"),
        ("ro", "romanian"),
        ("da", "dansk"),
        ("sv", "svenska"),
        ("no", "norsk"),
        ("fi", "suomi"),
        ("tr", "turkce"),
        ("el", "greek"),
        ("he", "hebrew"),
        ("ar", "arabic"),
        ("zh", "jiantizhongwen"),
        ("ja", "nihongo"),
        ("ko", "hangul"),
    ],
)
def test_search_urls_map_supported_languages(code: str, language: str) -> None:
    assert get_engine("startpage").build_url("a & b", code.upper()) == (
        f"https://www.startpage.com/sp/search?query=a+%26+b&language={language}"
    )
    assert get_engine("brave").build_url("a & b", code.upper()) == (
        f"https://search.brave.com/search?q=a+%26+b+lang%3A{code}"
    )


@pytest.mark.parametrize("lang", [None, "", "uk", "en-US"])
def test_search_urls_omit_unknown_or_missing_language(lang: str | None) -> None:
    assert get_engine("startpage").build_url("c++", lang) == (
        "https://www.startpage.com/sp/search?query=c%2B%2B"
    )
    assert get_engine("brave").build_url("c++", lang) == "https://search.brave.com/search?q=c%2B%2B"


@pytest.mark.parametrize("engine", ["startpage", "brave"])
def test_empty_query_is_rejected(engine: EngineName) -> None:
    with pytest.raises(ValueError, match="empty query"):
        get_engine(engine).build_url("", None)


def test_startpage_extracts_only_web_titles_and_descriptions() -> None:
    html = """
    <div class="weather"><a href="https://weather.test">Weather</a></div>
    <div class="ad"><div class="result">
      <a class="result-title result-link" href="https://ad.test">Ad</a>
    </div></div>
    <div class="w-gl"><div class="result">
      <a class="wgl-display-url" href="https://site.test">Site name</a>
      <a class="result-title result-link" href="https://www.example.test/a">
        <h2>Title &amp;   details</h2>
      </a>
      <p class="description">A <b>short</b>  description.</p>
      <div class="anonymous-view-link"><a href="https://browse.startpage.com">View</a></div>
    </div><div class="result">
      <a class="result-title result-link" href="https://www.google.com/url?q=https://site.test/p">
        Linked page
      </a>
    </div></div>
    """
    engine = get_engine("startpage")
    assert BeautifulSoup(html, "html.parser").select_one(", ".join(engine.ready_selectors))
    assert engine.parse_html(html, engine.build_url("title", None)) == [
        SearchResult(
            rank=1,
            title="Title & details",
            url="https://www.example.test/a",
            display_url="example.test › a",
            snippet="A short description.",
        ),
        SearchResult(
            rank=2,
            title="Linked page",
            url="https://www.google.com/url?q=https://site.test/p",
            display_url="site.test › p",
        ),
    ]


def test_brave_extracts_web_titles_without_site_name_or_cluster_links() -> None:
    html = """
    <div class="snippet" data-type="videos">
      <a href="https://videos.test"><div class="search-snippet-title">Videos</div></a>
    </div>
    <div class="snippet" data-type="ad">
      <a href="https://ad.test"><div class="search-snippet-title">Ad</div></a>
    </div>
    <div class="snippet" data-type="web">
      <a class="l1" href="http://example.test/a">
        <div class="site-name-wrapper">Site name</div>
        <div class="title search-snippet-title">Result <strong>title</strong></div>
      </a>
      <div class="generic-snippet"><div class="content">A   brief <b>summary</b>.</div></div>
      <div class="result-cluster"><a class="title" href="https://site.test">More</a></div>
    </div>
    """
    engine = get_engine("brave")
    assert BeautifulSoup(html, "html.parser").select_one(", ".join(engine.ready_selectors))
    assert engine.parse_html(html, engine.build_url("title", None)) == [
        SearchResult(
            rank=1,
            title="Result title",
            url="http://example.test/a",
            display_url="example.test › a",
            snippet="A brief summary.",
        )
    ]


@pytest.mark.parametrize(
    ("name", "row"),
    [
        (
            "startpage",
            (
                '<div class="w-gl"><div class="result">'
                '<a class="result-title result-link" href="{url}">{title}</a></div></div>'
            ),
        ),
        (
            "brave",
            (
                '<div class="snippet" data-type="web"><a href="{url}">'
                '<div class="search-snippet-title">{title}</div></a></div>'
            ),
        ),
    ],
)
def test_direct_results_drop_unresolved_links_and_keep_first_ten_unique_urls(
    name: EngineName, row: str
) -> None:
    engine = get_engine(name)
    invalid_urls = [
        "/go/v1#opaque",
        "https://search.brave.com/go/v1#opaque",
        "https://www.google.com/goto?url=opaque",
        "/relative",
        "//example.test/relative",
        "javascript:void(0)",
        "ftp://example.test",
        "https:///missing-host",
        "https://host.test:invalid",
    ]
    html = "".join(row.format(url=url, title="Invalid") for url in invalid_urls)
    html += row.format(url="https://example.test/0", title="First")
    html += "".join(
        row.format(url=f"https://example.test/{index}", title=str(index)) for index in range(12)
    )
    results = engine.parse_html(html, engine.build_url("title", None))
    assert results == [
        SearchResult(
            rank=index + 1,
            title=str(index) if index else "First",
            url=f"https://example.test/{index}",
        )
        for index in range(10)
    ]
