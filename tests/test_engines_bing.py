from base64 import urlsafe_b64encode
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from stealthserp.engines.bing import (
    BING_READY_SELECTORS,
    build_bing_url,
    parse_bing_html,
)
from stealthserp.engines.common import SearchResult

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "bing"


def _load_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def test_bing_ready_selectors_target_organic_b_algo_headings() -> None:
    assert BING_READY_SELECTORS == ("#b_results > li.b_algo:not(.b_ad) h2 a",)


def test_parse_bing_html_extracts_organic_rows_and_snippet_fallbacks() -> None:
    results = parse_bing_html(_load_fixture("results.html"))

    assert results == [
        SearchResult(
            rank=1,
            url="http://test.test",
            title="How can I read a local text file? - Stack Overflow",
            snippet="Yes, JavaScript can read local files with a File object.",
        ),
        SearchResult(
            rank=2,
            url="https://example.test/second",
            title="Second result title",
            snippet="Second snippet via the caption div fallback.",
        ),
        SearchResult(
            rank=3,
            url="https://example.test/third",
            title="Third result title",
            snippet="Third snippet via the bare paragraph fallback.",
        ),
        SearchResult(
            rank=4,
            url="https://example.test/fourth",
            title="Fourth result title",
            snippet="Fourth result title is echoed in this structural fallback snippet.",
        ),
        SearchResult(
            rank=5,
            url="https://example.test/fifth",
            title="Fifth result title",
            snippet="",
        ),
    ]


@pytest.mark.parametrize(
    "href", ["/ck/a?u=opaque", "https://www.bing.com/videos/riverview/relatedvideo?mid=1"]
)
def test_bing_wrappers_use_the_visible_cite(href: str) -> None:
    html = f"""<ol id="b_results">
      <li class="b_algo"><h2><a href="{href}">Title</a></h2>
      <cite>https://www.example.org › Videos › Clip</cite></li>
    </ol>"""
    (result,) = parse_bing_html(html)
    assert result.display_url == "example.org › Videos › Clip"
    assert result.type == "organic"


def test_parse_bing_html_excludes_ad_and_nested_carousel_rows() -> None:
    results = parse_bing_html(_load_fixture("ads.html"))

    assert results == [
        SearchResult(
            rank=1,
            url="https://organic.test/one",
            title="Organic one",
            snippet="Organic snippet one.",
        ),
        SearchResult(
            rank=2,
            url="https://organic.test/two",
            title="Organic two",
            snippet="Organic snippet two.",
        ),
    ]


def test_parse_bing_html_skips_invalid_rows() -> None:
    results = parse_bing_html(_load_fixture("skipped-rows.html"))

    assert results == [
        SearchResult(
            rank=1,
            url="https://ok.test/kept",
            title="Kept row",
            snippet="Kept snippet.",
        )
    ]


def test_parse_bing_html_unwraps_ck_a_urls_and_preserves_non_decodable_hrefs() -> None:
    results = parse_bing_html(_load_fixture("url-rules.html"))

    assert [item.url for item in results] == [
        "https://publisher.test/page",
        "https://www.bing.com/ck/a?u=zzzznota1",
        "https://www.bing.com/ck/a?u=a1abc[def]",
        "https://www.bing.com/ck/a?u=a1YWFhY",
        "https://publisher.test/page=",
        "https://www.bing.com/ck/a?u=a1bm90YXVybA",
        "https://www.bing.com/ck/a?u=a1ZnRwOi8vZmlsZXMudGVzdC9hcmNoaXZlLnRhcg",
        "https://direct.test/page",
        "https://publisher.test/page?q=1",
    ]
    assert [item.rank for item in results] == list(range(1, 10))


@pytest.mark.parametrize(
    "href",
    [
        "https://www.bing.com/%63k/a?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl",
        "/%63k/a?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl",
        "https://www.bing.com/%63%6B%2F%61?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl",
    ],
)
def test_parse_bing_html_unwraps_percent_encoded_ck_a_paths(href: str) -> None:
    html = f"""<ol id="b_results">
      <li class="b_algo"><h2><a href="{href}">Encoded wrapper</a></h2></li>
    </ol>"""

    assert parse_bing_html(html) == [
        SearchResult(rank=1, url="https://publisher.test/page", title="Encoded wrapper", snippet="")
    ], f"href={href!r}"


@pytest.mark.parametrize(
    "href",
    [
        "https://www.bing.com/ck/%ZZ?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl",
        "https://www.bing.com/ck/%FF?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl",
        "https://example.test/%63k/a?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl",
    ],
)
def test_parse_bing_html_keeps_original_href_for_invalid_or_external_ck_a_paths(
    href: str,
) -> None:
    html = f"""<ol id="b_results">
      <li class="b_algo"><h2><a href="{href}">Kept href</a></h2></li>
    </ol>"""

    assert parse_bing_html(html) == [
        SearchResult(rank=1, url=href, title="Kept href", snippet="")
    ], f"href={href!r}"


def _bing_click_url(target: str) -> str:
    token = urlsafe_b64encode(target.encode()).decode().rstrip("=")
    return f"/ck/a?u=a1{token}"


def test_bing_player_urls_are_unwrapped_and_deduplicated_without_session_ids() -> None:
    player = "/videos/riverview/relatedvideo?q=test&ru=%2fsearch%3fq%3dx&mid=video-id"
    links = [
        _bing_click_url(player + "&msockid=one"),
        _bing_click_url("//www.bing.com" + player + "&msockid=two"),
        "https://www.bing.com" + player + "&msockid=three",
    ]
    rows = "".join(
        f'<li class="b_algo"><h2><a href="{href}">Video {index}</a></h2></li>'
        for index, href in enumerate(links)
    )
    results = parse_bing_html(f'<ol id="b_results">{rows}</ol>')

    expected = "https://www.bing.com/videos/riverview/relatedvideo?mid=video-id&q=test&ru=%2Fsearch%3Fq%3Dx"
    assert results == [SearchResult(1, "Video 0", expected)]


@pytest.mark.parametrize(
    "target",
    [
        "/videos/riverview/relatedvideo?msockid=one",
        "https://bing.com/videos/riverview/relatedvideo?mid=&msockid=one",
        "//user@bing.com/videos/riverview/relatedvideo?mid=one",
        "//example.test/videos/riverview/relatedvideo?mid=one",
        "ftp://bing.com/videos/riverview/relatedvideo?mid=one",
    ],
)
def test_bing_keeps_wrapper_when_player_is_invalid(target: str) -> None:
    href = _bing_click_url(target)
    html = f'<ol id="b_results"><li class="b_algo"><h2><a href="{href}">Video</a></h2></li></ol>'
    assert parse_bing_html(html) == [SearchResult(1, "Video", href)]


def test_parse_bing_html_normalizes_nel_and_preserves_bom() -> None:
    html = """<ol id="b_results">
      <li class="b_algo">
        <h2><a href="https://example.test/space">Alpha\u0085Beta\ufeffGamma</a></h2>
        <div class="b_caption"><p>One\u0085Two\ufeffThree</p></div>
      </li>
    </ol>"""

    assert parse_bing_html(html) == [
        SearchResult(
            rank=1,
            url="https://example.test/space",
            title="Alpha Beta\ufeffGamma",
            snippet="One Two\ufeffThree",
        )
    ]


def test_parse_bing_html_uses_title_fallbacks() -> None:
    results = parse_bing_html(_load_fixture("title-fallbacks.html"))

    assert [item.title for item in results] == [
        "Aria label title",
        "Title attribute fallback",
        "Plain h2 text fallback",
    ]


@pytest.mark.parametrize("fixture_name", ["no-results.html", "no-results-with-row.html"])
def test_parse_bing_html_returns_empty_for_no_results_fixtures(fixture_name: str) -> None:
    assert parse_bing_html(_load_fixture(fixture_name)) == [], f"fixture={fixture_name}"


def test_parse_bing_html_keeps_results_when_no_results_phrase_relies_on_whitespace_inline_node() -> (
    None
):
    html = """
      <main>There are no results<span> </span>for this search</main>
      <ol id="b_results">
        <li class="b_algo"><h2><a href="https://example.test/kept">Kept row</a></h2></li>
      </ol>
    """

    assert parse_bing_html(html) == [
        SearchResult(rank=1, url="https://example.test/kept", title="Kept row", snippet="")
    ]


def test_parse_bing_html_ignores_no_results_marker_inside_script_tag() -> None:
    results = parse_bing_html(_load_fixture("script-marker.html"))

    assert results == [
        SearchResult(
            rank=1,
            url="https://script.test/row",
            title="Script marker row",
            snippet="Snippet survives the script marker.",
        )
    ]


def test_parse_bing_html_returns_empty_for_document_without_rows() -> None:
    assert parse_bing_html("<html><body></body></html>") == []


def test_parse_bing_html_deduplicates_urls_and_limits_to_ten() -> None:
    rows = [
        '<li class="b_algo"><h2><a href="https://dup.test/0">First</a></h2></li>',
        '<li class="b_algo"><h2><a href="https://dup.test/0">Duplicate</a></h2></li>',
        *[
            f'<li class="b_algo"><h2><a href="https://dup.test/{index}">Row {index}</a></h2></li>'
            for index in range(1, 13)
        ],
    ]
    html = f'<html><body><ol id="b_results">{"".join(rows)}</ol></body></html>'

    results = parse_bing_html(html)

    assert len(results) == 10
    assert [item.rank for item in results] == list(range(1, 11))
    assert results[0].title == "First"
    assert results[9].url == "https://dup.test/9"


def test_bing_date_operators_use_ascii_word_boundaries_and_digits() -> None:
    url = build_bing_url("éafter:2024-01-01 before:2024-02-01é after:２０２５-01-01")
    assert parse_qs(urlsplit(url).query) == {
        "filters": ['ex1:"ez5_19723_19754"'],
        "q": ["é é after:２０２５-01-01"],
    }


def test_build_bing_url_encodes_default_query_and_date_operators() -> None:
    assert (
        build_bing_url("how to read a file in JS")
        == "https://www.bing.com/search?q=how+to+read+a+file+in+JS"
    )
    assert (
        build_bing_url("vpn & firewall 検索")
        == "https://www.bing.com/search?q=vpn+%26+firewall+%E6%A4%9C%E7%B4%A2"
    )
    assert build_bing_url("release notes after:2024-01-01 before:2024-02-01") == (
        "https://www.bing.com/search?filters=ex1%3A%22ez5_19723_19754%22&q=release+notes"
    )
    assert build_bing_url("notes after:2023-12-01 AFTER:2024-01-01 Before:2024-02-01") == (
        "https://www.bing.com/search?filters=ex1%3A%22ez5_19723_19754%22&q=notes"
    )
    assert (
        build_bing_url("release notes after:2024-01-01")
        == "https://www.bing.com/search?q=release+notes"
    )
    assert build_bing_url("notes after:0099-01-01 before:0099-01-02") == (
        "https://www.bing.com/search?filters=ex1%3A%22ez5_-683368_-683367%22&q=notes"
    )


@pytest.mark.parametrize(
    ("query", "error_pattern"),
    [
        ("", "empty query built"),
        ("after:2024-01-01 before:2024-02-01", "empty query built"),
        ("notes after:2024-02-30 before:2024-03-01", "invalid date format"),
        ("notes after:2024-03-01 before:2024-01-01", "start date must not be after end date"),
    ],
)
def test_build_bing_url_rejects_invalid_queries_and_dates(
    query: str,
    error_pattern: str,
) -> None:
    with pytest.raises(ValueError, match=error_pattern):
        build_bing_url(query)


@pytest.mark.parametrize(
    ("lang", "expected_mkt"),
    [
        ("en", "en-US"),
        ("de", "de-DE"),
        ("ru", "ru-RU"),
        ("fr", "fr-FR"),
        ("es", "es-ES"),
        ("it", "it-IT"),
        ("pt", "pt-BR"),
        ("zh", "zh-CN"),
        ("ja", "ja-JP"),
        ("ko", "ko-KR"),
        ("nl", "nl-NL"),
        ("pl", "pl-PL"),
        ("tr", "tr-TR"),
        ("ar", "ar-SA"),
        ("JA", "ja-JP"),
    ],
)
def test_build_bing_url_sets_mkt_for_all_14_mapped_languages(
    lang: str,
    expected_mkt: str,
) -> None:
    url = build_bing_url("weather", lang=lang)

    assert url == f"https://www.bing.com/search?mkt={expected_mkt}&q=weather", f"lang={lang!r}"


@pytest.mark.parametrize("lang", ["sv", "xx", "  ", None])
def test_build_bing_url_omits_mkt_for_unmapped_or_empty_language(lang: str | None) -> None:
    url = build_bing_url("weather", lang=lang)

    assert url == "https://www.bing.com/search?q=weather", f"lang={lang!r}"
