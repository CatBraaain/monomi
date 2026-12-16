from base64 import urlsafe_b64encode
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from stealthweb.engines.bing import BING_READY_SELECTORS, build_bing_url, parse_bing_html
from stealthweb.engines.common import SearchResult

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "bing"


def _load_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def _row(href: str, title: str, body: str = "") -> str:
    return f'<li class="b_algo"><h2><a href="{href}">{title}</a></h2>{body}</li>'


def _page(*rows: str) -> str:
    return f'<ol id="b_results">{"".join(rows)}</ol>'


def _bing_click_url(target: str) -> str:
    token = urlsafe_b64encode(target.encode()).decode().rstrip("=")
    return f"/ck/a?u=a1{token}"


def test_bing_ready_selectors_target_organic_b_algo_headings() -> None:
    assert BING_READY_SELECTORS == ("#b_results > li.b_algo:not(.b_ad) h2 a",)


def test_parse_bing_html_extracts_organic_rows_and_caption_snippets() -> None:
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
    html = _page(
        f"""<li class="b_algo"><h2><a href="{href}">Title</a></h2>
      <cite>https://www.example.org › Videos › Clip</cite></li>"""
    )
    (result,) = parse_bing_html(html)
    assert result.display_url == "example.org › Videos › Clip"
    assert result.type == "organic"


def test_parse_bing_html_excludes_ad_and_nested_carousel_rows() -> None:
    results = parse_bing_html(_load_fixture("ads.html"))

    assert [item.url for item in results] == [
        "https://organic.test/one",
        "https://organic.test/two",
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
    assert parse_bing_html(_page(_row(href, "Encoded wrapper"))) == [
        SearchResult(rank=1, url="https://publisher.test/page", title="Encoded wrapper", snippet="")
    ], f"href={href!r}"


@pytest.mark.parametrize(
    "host",
    ["www.bing.com", "bing.com", "cn.bing.com", "www4.bing.com"],
)
def test_parse_bing_html_unwraps_ck_a_on_bing_hosts(host: str) -> None:
    href = f"https://{host}/ck/a?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl"

    assert parse_bing_html(_page(_row(href, "Wrapped"))) == [
        SearchResult(rank=1, url="https://publisher.test/page", title="Wrapped", snippet="")
    ], f"host={host!r}"


@pytest.mark.parametrize(
    "href",
    [
        "https://example.test/ck/a?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl",
        "https://www.bing.com.example.org/ck/a?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl",
        "https://notbing.com/ck/a?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl",
        "https://www.bing.com/ck/%FF?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl",
        "https://example.test/%63k/a?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl",
    ],
)
def test_parse_bing_html_keeps_original_href_for_invalid_or_external_ck_a_paths(
    href: str,
) -> None:
    assert parse_bing_html(_page(_row(href, "Kept href"))) == [
        SearchResult(rank=1, url=href, title="Kept href", snippet="")
    ], f"href={href!r}"


def test_bing_player_links_are_resolved_to_absolute_urls_and_shown_by_cite() -> None:
    player = "/videos/riverview/relatedvideo?q=test&ru=%2fsearch%3fq%3dx&mid=video-id"
    links = [
        _bing_click_url(player + "&msockid=one"),
        _bing_click_url("//www.bing.com" + player + "&msockid=two"),
        _bing_click_url("https://www.bing.com" + player + "&msockid=three"),
    ]
    rows = [
        f"""<li class="b_algo"><h2><a href="{href}">Video {index}</a></h2>
        <cite>https://www.example.org › Videos › Clip {index}</cite></li>"""
        for index, href in enumerate(links)
    ]

    results = parse_bing_html(_page(*rows))

    player_url = "https://www.bing.com/videos/riverview/relatedvideo?q=test&ru=%2fsearch%3fq%3dx&mid=video-id"
    assert [(item.url, item.display_url) for item in results] == [
        (f"{player_url}&msockid=one", "example.org › Videos › Clip 0"),
        (f"{player_url}&msockid=two", "example.org › Videos › Clip 1"),
        (f"{player_url}&msockid=three", "example.org › Videos › Clip 2"),
    ]


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        (
            "/videos/riverview/relatedvideo?msockid=one",
            "https://www.bing.com/videos/riverview/relatedvideo?msockid=one",
        ),
        (
            "https://bing.com/videos/riverview/relatedvideo?mid=&msockid=one",
            "https://bing.com/videos/riverview/relatedvideo?mid=&msockid=one",
        ),
        (
            "//user@bing.com/videos/riverview/relatedvideo?mid=one",
            "https://user@bing.com/videos/riverview/relatedvideo?mid=one",
        ),
        (
            "//example.test/videos/riverview/relatedvideo?mid=one",
            "https://example.test/videos/riverview/relatedvideo?mid=one",
        ),
        ("ftp://bing.com/videos/riverview/relatedvideo?mid=one", None),
        ("notaural", None),
    ],
)
def test_bing_decoded_targets_are_resolved_against_bing_or_wrappers_kept(
    target: str, expected: str | None
) -> None:
    href = _bing_click_url(target)
    (result,) = parse_bing_html(_page(_row(href, "Video")))
    assert result.url == (expected if expected is not None else f"https://www.bing.com{href}")


def test_parse_bing_html_normalizes_nel_and_preserves_bom() -> None:
    html = _page(
        """<li class="b_algo">
        <h2><a href="https://example.test/space">Alpha\u0085Beta\ufeffGamma</a></h2>
        <div class="b_caption"><p>One\u0085Two\ufeffThree</p></div>
      </li>"""
    )

    assert parse_bing_html(html) == [
        SearchResult(
            rank=1,
            url="https://example.test/space",
            title="Alpha Beta\ufeffGamma",
            snippet="One Two\ufeffThree",
        )
    ]


def test_parse_bing_html_skips_rows_with_malformed_hrefs_and_keeps_other_rows() -> None:
    undecodable_href = "/ck/a?u=a1YWFhY"
    html = _page(
        _row("https://[invalid", "Broken"),
        _row("https://plain.test/one", "Kept"),
        _row(undecodable_href, "Undecodable target"),
    )

    assert [item.url for item in parse_bing_html(html)] == [
        "https://plain.test/one",
        f"https://www.bing.com{undecodable_href}",
    ]


def test_parse_bing_html_uses_title_fallbacks() -> None:
    results = parse_bing_html(_load_fixture("title-fallbacks.html"))

    assert [(item.title, item.url, item.snippet) for item in results] == [
        ("Aria label title", "https://fallback.test/aria", "Aria snippet."),
        ("Title attribute fallback", "https://fallback.test/attr", "Attr snippet."),
        ("Plain h2 text fallback", "https://fallback.test/h2", "H2 snippet."),
    ]


def test_parse_bing_html_adopts_rows_with_empty_link_text_and_aria_label() -> None:
    html = _page(
        """<li class="b_algo"><h2><a aria-label="Real title" href="https://fallback.test/real"></a></h2>
        <div class="b_caption"><p>Snippet.</p></div></li>"""
    )

    assert [(item.title, item.snippet) for item in parse_bing_html(html)] == [
        ("Real title", "Snippet.")
    ]


def test_parse_bing_html_skips_rows_without_any_title() -> None:
    html = _page(
        """<li class="b_algo"><h2><a href="https://fallback.test/untitled"></a></h2>
        <div class="b_caption"><p>Snippet.</p></div></li>""",
        _row("https://plain.test/one", "Kept"),
    )

    assert [item.title for item in parse_bing_html(html)] == ["Kept"]


def test_parse_bing_html_extracts_snippet_outside_source_and_title_blocks() -> None:
    html = _page(
        """<li class="b_algo"><div class="b_tpcn"><a href="https://example.org"><cite>example.org › docs</cite></a></div>
        <h2><a href="https://example.org/docs">Guide</a></h2><section><p>Actual text.</p></section></li>"""
    )

    (result,) = parse_bing_html(html)

    assert result.title == "Guide"
    assert result.snippet == "Actual text."
    assert result.display_url == "example.org › docs"


def test_parse_bing_html_extracts_snippet_after_source_block() -> None:
    html = _page(
        """<li class="b_algo"><div class="b_tpcn"><a href="https://example.org">Example</a></div>
        <h2><a href="https://example.org/docs">Guide</a></h2><div>Real snippet</div></li>"""
    )

    (result,) = parse_bing_html(html)

    assert result.title == "Guide"
    assert result.snippet == "Real snippet"


def test_parse_bing_html_keeps_wrapper_for_non_ascii_click_token() -> None:
    html = _page(
        _row("/ck/a?u=a1%C3%A9", "Non-ASCII token"), _row("https://plain.test/one", "Kept")
    )

    assert [(item.title, item.url) for item in parse_bing_html(html)] == [
        ("Non-ASCII token", "https://www.bing.com/ck/a?u=a1%C3%A9"),
        ("Kept", "https://plain.test/one"),
    ]


def test_parse_bing_html_returns_empty_for_document_without_rows() -> None:
    assert parse_bing_html("<html><body></body></html>") == []


def test_parse_bing_html_deduplicates_urls_and_limits_to_ten() -> None:
    rows = [
        _row("https://dup.test/0", "First"),
        _row("https://dup.test/0", "Duplicate"),
        *[_row(f"https://dup.test/{index}", f"Row {index}") for index in range(1, 13)],
    ]
    html = f"<html><body>{_page(*rows)}</body></html>"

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
    assert build_bing_url("a  b") == "https://www.bing.com/search?q=a++b"
    assert build_bing_url("   ") == "https://www.bing.com/search?q=+++"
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
    assert build_bing_url("release notes after:2024-01-01") == (
        "https://www.bing.com/search?q=release+notes"
    )
    assert build_bing_url("notes after:0099-01-01 before:0099-01-02") == (
        "https://www.bing.com/search?filters=ex1%3A%22ez5_-683368_-683367%22&q=notes"
    )
    assert build_bing_url("a after:2024-01-01 b") == "https://www.bing.com/search?q=a+b"
    assert build_bing_url("a  b after:2024-01-01 c") == "https://www.bing.com/search?q=a+b+c"


def test_build_bing_url_ignores_single_sided_invalid_dates() -> None:
    assert build_bing_url("notes after:2024-02-30") == "https://www.bing.com/search?q=notes"
    assert build_bing_url("notes before:2024-13-01") == "https://www.bing.com/search?q=notes"
    assert build_bing_url("a after:2024-02-30 after:2024-03-01 before:2024-04-01") == (
        "https://www.bing.com/search?filters=ex1%3A%22ez5_19783_19814%22&q=a"
    )


@pytest.mark.parametrize(
    ("query", "error_pattern"),
    [
        ("", "empty query built"),
        ("after:2024-01-01 before:2024-02-01", "empty query built"),
        ("notes after:2024-03-01 before:2024-01-01", "start date must not be after end date"),
        ("weather after:2026-10-01 before:2026-09-01", "start date must not be after end date"),
        ("notes after:2024-02-30 before:2024-03-01", "invalid date format"),
        ("notes after:2024-01-01 after:2024-02-30 before:2024-03-01", "invalid date format"),
        ("notes after:2024-01-01 before:2024-03-01 before:2024-02-30", "invalid date format"),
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


@pytest.mark.parametrize("lang", ["sv", "xx", "  ", "", None])
def test_build_bing_url_omits_mkt_for_unmapped_or_empty_language(lang: str | None) -> None:
    url = build_bing_url("weather", lang=lang)

    assert url == "https://www.bing.com/search?q=weather", f"lang={lang!r}"
