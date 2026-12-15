from pathlib import Path

import pytest

from stealthserp.engines.common import SearchResult
from stealthserp.engines.google import (
    GOOGLE_READY_SELECTORS,
    build_google_url,
    parse_google_html,
)

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "google"
PAGE_URL = "https://www.google.com/search?q=test&hl=ja"


def _load_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def test_google_ready_selectors_target_primary_rows_and_linked_titles_in_broad_rows() -> None:
    assert GOOGLE_READY_SELECTORS == (
        "div.tF2Cxc:not(:has(div.tF2Cxc))",
        "div[data-hveid][data-ved] a h3",
    )


def test_parse_google_html_extracts_organic_rows_and_snippet_fallbacks() -> None:
    results = parse_google_html(_load_fixture("results.html"), PAGE_URL)

    assert results == [
        SearchResult(
            rank=1,
            url="http://test.test",
            title="First   result\n                  title",
            snippet="First snippet   with extra\n              spaces and markup.",
        ),
        SearchResult(
            rank=2,
            url="https://example.test/second",
            title="Second result title",
            snippet="Second snippet via VwiC3b fallback.",
        ),
        SearchResult(
            rank=3,
            url="https://example.test/third",
            title="Third result title",
            snippet="Third snippet via structural fallback.",
        ),
        SearchResult(
            rank=4,
            url="https://example.test/fourth",
            title="Fourth result title",
            snippet="",
        ),
    ]


def test_parse_google_html_excludes_ads_and_invalid_rows_while_keeping_empty_title() -> None:
    results = parse_google_html(_load_fixture("ads-and-invalid.html"), PAGE_URL)

    assert results == [
        SearchResult(
            rank=1,
            url="https://plain.test/ok",
            title="Organic after ads",
            snippet="Organic snippet.",
        ),
        SearchResult(
            rank=2,
            url="https://plain.test/empty",
            title="",
            snippet="Snippet without title.",
        ),
    ]


def test_parse_google_html_falls_back_to_broad_selector_when_no_primary_rows_exist() -> None:
    results = parse_google_html(_load_fixture("broad-results.html"), PAGE_URL)

    assert results == [
        SearchResult(
            rank=1,
            url="https://broad.test/one",
            title="Broad first",
            snippet="Broad snippet one.",
        ),
        SearchResult(
            rank=2,
            url="https://broad.test/two",
            title="Broad second",
            snippet="Broad snippet two.",
        ),
    ]


def test_parse_google_html_does_not_fall_back_to_broad_rows_when_primary_row_lacks_h3() -> None:
    html = """
      <div class="tF2Cxc">Primary row without a title</div>
      <div data-hveid="1" data-ved="1"><a href="https://broad.test/one"><h3>Broad row</h3></a></div>
    """

    assert parse_google_html(html, PAGE_URL) == []


def test_parse_google_html_selects_only_innermost_tf2cxc_containers() -> None:
    results = parse_google_html(_load_fixture("nested-results.html"), PAGE_URL)

    assert results == [
        SearchResult(
            rank=1,
            url="https://nested.test/first",
            title="Inner first title",
            snippet="Inner first snippet.",
        ),
        SearchResult(
            rank=2,
            url="https://nested.test/second",
            title="Inner second title",
            snippet="Inner second snippet.",
        ),
        SearchResult(
            rank=3,
            url="https://nested.test/third",
            title="Inner third title",
            snippet="Inner third snippet.",
        ),
    ]


def test_parse_google_html_unwraps_wrapped_links_fixture() -> None:
    results = parse_google_html(_load_fixture("wrapped-links.html"), PAGE_URL)

    assert [item.url for item in results] == [
        "https://target.test/unwrapped",
        "https://absolute.test/q",
        "https://www.google.com/goto?url=CAESabc",
        "https://www.google.com/relative/path?from=serp",
    ]


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        ("/url?url=https%3A%2F%2Ftarget.test%2Ffrom-url", "https://target.test/from-url"),
        (
            "/goto?url=https%3A%2F%2Ftarget.test%2Ffrom-goto-url",
            "https://target.test/from-goto-url",
        ),
        ("/goto?q=http%3A%2F%2Ftarget.test%2Ffrom-goto-q", "http://target.test/from-goto-q"),
        ("/url?adurl=https%3A%2F%2Ftarget.test%2Ffrom-adurl", "https://target.test/from-adurl"),
        (
            (
                "https://www.google.com/url?url=https%3A%2F%2Ffirst.test%2Fa"
                "&q=https%3A%2F%2Fsecond.test%2Fb&adurl=https%3A%2F%2Fthird.test%2Fc"
            ),
            "https://first.test/a",
        ),
        (
            (
                "https://www.google.com/url?q=https%3A%2F%2Fsecond.test%2Fb"
                "&adurl=https%3A%2F%2Fthird.test%2Fc"
            ),
            "https://second.test/b",
        ),
        (
            (
                "https://www.google.com/url?url=javascript%3Aalert(1)"
                "&q=ftp%3A%2F%2Ffiles.test%2Fa&adurl=https%3A%2F%2Ftarget.test%2Fok"
            ),
            "https://target.test/ok",
        ),
        (
            (
                "https://www.google.com/url?url=CAESopaque&q=%2Frelative%2Fpath"
                "&adurl=http%3A%2F%2Ftarget.test%2Fhttp"
            ),
            "http://target.test/http",
        ),
        (
            (
                "https://www.google.com/url?url=mailto%3Auser%40example.test"
                "&q=https%3A%2F%2Ftarget.test%2Fnext"
            ),
            "https://target.test/next",
        ),
        (
            "https://www.google.co.uk/goto?url=https%3A%2F%2Ftarget.test%2Fuk",
            "https://target.test/uk",
        ),
        ("https://www.google.co.jp/url?q=https%3A%2F%2Ftarget.test%2Fjp", "https://target.test/jp"),
        (
            "https://www.google.com.au/url?adurl=https%3A%2F%2Ftarget.test%2Fau",
            "https://target.test/au",
        ),
        ("https://google.de/goto?url=https%3A%2F%2Ftarget.test%2Fde", "https://target.test/de"),
        (
            "https://m.google.com/url?q=https%3A%2F%2Ftarget.test%2Fmobile",
            "https://target.test/mobile",
        ),
        (
            "https://maps.google.co.jp/goto?url=https%3A%2F%2Ftarget.test%2Fmaps",
            "https://target.test/maps",
        ),
        (
            "https://WWW.GOOGLE.COM./URL/?url=https%3A%2F%2Ftarget.test%2Fupper",
            "https://target.test/upper",
        ),
        (
            "//www.google.com/url?q=https%3A%2F%2Ftarget.test%2Fproto-rel",
            "https://target.test/proto-rel",
        ),
        (
            "https://www.google.com/%75rl?q=https%3A%2F%2Ftarget.test%2Fencoded",
            "https://target.test/encoded",
        ),
    ],
)
def test_parse_google_html_unwraps_google_redirect_links(href: str, expected: str) -> None:
    html = f'<div class="tF2Cxc"><a href="{href}"><h3>Wrapped title</h3></a></div>'

    assert parse_google_html(html, PAGE_URL) == [
        SearchResult(rank=1, url=expected, title="Wrapped title", snippet="")
    ], f"href={href!r}"


def test_parse_google_html_unwraps_relative_redirects_against_non_google_page_url() -> None:
    html = """
      <div class="tF2Cxc"><a href="/url?url=https%3A%2F%2Ftarget.test%2Fone"><h3>One</h3></a></div>
      <div class="tF2Cxc"><a href="/goto?q=https%3A%2F%2Ftarget.test%2Ftwo"><h3>Two</h3></a></div>
    """

    assert parse_google_html(html, "https://mirror.example/serp") == [
        SearchResult(rank=1, url="https://target.test/one", title="One", snippet=""),
        SearchResult(rank=2, url="https://target.test/two", title="Two", snippet=""),
    ]


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        (
            "https://example.org/url?q=https%3A%2F%2Ftarget.test%2Fignored",
            "https://example.org/url?q=https%3A%2F%2Ftarget.test%2Fignored",
        ),
        (
            "https://google.example.org/url?q=https%3A%2F%2Ftarget.test%2Fignored",
            "https://google.example.org/url?q=https%3A%2F%2Ftarget.test%2Fignored",
        ),
        (
            "https://www.google.com.example.org/goto?url=https%3A%2F%2Ftarget.test%2Fignored",
            "https://www.google.com.example.org/goto?url=https%3A%2F%2Ftarget.test%2Fignored",
        ),
        (
            "https://google.github.io/url?q=https%3A%2F%2Ftarget.test%2Fignored",
            "https://google.github.io/url?q=https%3A%2F%2Ftarget.test%2Fignored",
        ),
        (
            "https://google.invalid/goto?url=https%3A%2F%2Ftarget.test%2Fignored",
            "https://google.invalid/goto?url=https%3A%2F%2Ftarget.test%2Fignored",
        ),
        (
            "//external.test/url?q=https%3A%2F%2Ftarget.test%2Fignored",
            "https://external.test/url?q=https%3A%2F%2Ftarget.test%2Fignored",
        ),
        (
            "https://www.google.com/search?q=https%3A%2F%2Ftarget.test%2Fignored",
            "https://www.google.com/search?q=https%3A%2F%2Ftarget.test%2Fignored",
        ),
        (
            "https://developers.google.com/edu/python?url=https%3A%2F%2Ftarget.test%2Fignored",
            "https://developers.google.com/edu/python?url=https%3A%2F%2Ftarget.test%2Fignored",
        ),
        (
            "https://www.google.com/url?q=javascript%3Aalert(1)",
            "https://www.google.com/url?q=javascript%3Aalert(1)",
        ),
        (
            "https://www.google.com/url?q=ftp%3A%2F%2Ffiles.test%2Farchive",
            "https://www.google.com/url?q=ftp%3A%2F%2Ffiles.test%2Farchive",
        ),
        (
            "/url?q=%2Frelative%2Ftarget",
            "https://www.google.com/url?q=%2Frelative%2Ftarget",
        ),
        (
            "/url?url=https%3A%2F%2F%2Fmissing-host",
            "https://www.google.com/url?url=https%3A%2F%2F%2Fmissing-host",
        ),
    ],
)
def test_parse_google_html_does_not_unwrap_non_redirect_or_invalid_targets(
    href: str,
    expected: str,
) -> None:
    html = f'<div class="tF2Cxc"><a href="{href}"><h3>Kept title</h3></a></div>'

    assert parse_google_html(html, PAGE_URL) == [
        SearchResult(rank=1, url=expected, title="Kept title", snippet="")
    ], f"href={href!r}"


@pytest.mark.parametrize(
    "href",
    [
        "https://www.googleadservices.com/pagead/aclk?adurl=https%3A%2F%2Fads.test%2Fone",
        "https://googleadservices.com/pagead/aclk?adurl=https%3A%2F%2Fads.test%2Ftwo",
        "https://www.google.com/aclk?sa=l&adurl=https%3A%2F%2Fads.test%2Fthree",
        "https://www.google.com/pagead/aclk?adurl=https%3A%2F%2Fads.test%2Ffour",
        "https://www.google.co.uk/aclk?sa=l&adurl=https%3A%2F%2Fads.test%2Ffive",
        "https://www.google.co.jp/pagead/aclk?adurl=https%3A%2F%2Fads.test%2Fsix",
        "/aclk?sa=l&adurl=https%3A%2F%2Fads.test%2Fseven",
        "/pagead/aclk?adurl=https%3A%2F%2Fads.test%2Feight",
    ],
)
def test_parse_google_html_excludes_ad_redirect_links(href: str) -> None:
    html = f'<div class="tF2Cxc"><a href="{href}"><h3>Ad title</h3></a></div>'

    assert parse_google_html(html, PAGE_URL) == [], f"href={href!r}"


@pytest.mark.parametrize("fixture_name", ["no-results-stats.html", "no-results-text.html"])
def test_parse_google_html_returns_empty_for_no_results_fixtures(fixture_name: str) -> None:
    assert parse_google_html(_load_fixture(fixture_name), PAGE_URL) == [], f"fixture={fixture_name}"


def test_parse_google_html_parses_many_results_stats_fixture() -> None:
    results = parse_google_html(_load_fixture("many-results-stats.html"), PAGE_URL)

    assert results == [
        SearchResult(
            rank=1,
            url="https://many.test/one",
            title="Many first",
            snippet="Many snippet one.",
        )
    ]


def test_parse_google_html_returns_empty_for_document_without_rows() -> None:
    assert parse_google_html("<html><body></body></html>", PAGE_URL) == []


def test_parse_google_html_deduplicates_urls_and_limits_to_ten() -> None:
    rows = [
        '<div class="tF2Cxc"><a href="https://dup.test/0"><h3>First</h3></a></div>',
        '<div class="tF2Cxc"><a href="https://dup.test/0"><h3>Duplicate</h3></a></div>',
        *[
            f'<div class="tF2Cxc"><a href="https://dup.test/{index}"><h3>Row {index}</h3></a></div>'
            for index in range(1, 13)
        ],
    ]
    html = f"<html><body>{''.join(rows)}</body></html>"

    results = parse_google_html(html, PAGE_URL)

    assert len(results) == 10
    assert [item.rank for item in results] == list(range(1, 11))
    assert results[0].title == "First"
    assert results[9].url == "https://dup.test/9"


def test_build_google_url_uses_openserp_defaults_and_encodes_query() -> None:
    assert build_google_url("how to fetch in JS") == (
        "https://www.google.com/search?"
        "ie=UTF-8&oq=how+to+fetch+in+JS&pws=0&q=how+to+fetch+in+JS&sourceid=chrome"
    )
    assert build_google_url("vpn & firewall フェッチ") == (
        "https://www.google.com/search?"
        "ie=UTF-8&oq=vpn+%26+firewall+%E3%83%95%E3%82%A7%E3%83%83%E3%83%81"
        "&pws=0&q=vpn+%26+firewall+%E3%83%95%E3%82%A7%E3%83%83%E3%83%81&sourceid=chrome"
    )


@pytest.mark.parametrize(
    ("lang", "expected_gl", "expected_hl"),
    [
        ("en", "us", "en"),
        ("zh", "cn", "zh"),
        ("pt", "br", "pt"),
        ("ja", "jp", "ja"),
        ("ko", "kr", "ko"),
        ("JA", "jp", "ja"),
    ],
)
def test_build_google_url_sets_gl_and_hl_for_mapped_languages(
    lang: str,
    expected_gl: str,
    expected_hl: str,
) -> None:
    url = build_google_url("weather", lang=lang)

    assert f"gl={expected_gl}&hl={expected_hl}&" in url, f"lang={lang!r} url={url!r}"


@pytest.mark.parametrize("lang", ["fr", "DE", "xx", ""])
def test_build_google_url_sets_only_hl_for_unmapped_languages(lang: str) -> None:
    url = build_google_url("weather", lang=lang)

    assert "gl=" not in url, f"lang={lang!r} url={url!r}"
    assert f"hl={lang.lower()}&" in url, f"lang={lang!r} url={url!r}"


def test_build_google_url_preserves_spaces_around_language() -> None:
    assert build_google_url("weather", lang=" JA ").startswith(
        "https://www.google.com/search?hl=+ja+&"
    )


def test_build_google_url_rejects_empty_query() -> None:
    with pytest.raises(ValueError, match="empty query"):
        build_google_url("")
