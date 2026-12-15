from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError

from stealthserp.engines import google as google_module
from stealthserp.engines.common import SearchResult
from stealthserp.engines.google import (
    GOOGLE_READY_SELECTORS,
    OPAQUE_LINK_REQUEST_TIMEOUT_MS,
    build_google_url,
    is_opaque_google_redirect,
    parse_google_html,
    resolve_google_result_urls,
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


@pytest.mark.parametrize(
    ("attribution", "expected"),
    [
        ('<cite> </cite><cite>example.org</cite><span class="VuuXrf">Reddit</span>', "reddit.com"),
        ('<span class="VuuXrf"> </span><span class="VuuXrf">Reddit</span>', ""),
    ],
)
def test_google_uses_only_the_first_cite_and_source_name(attribution: str, expected: str) -> None:
    html = f"""<div class="tF2Cxc">
      <a href="/goto?url=opaque"><h3>Title</h3></a>{attribution}
    </div>"""
    (result,) = parse_google_html(html, PAGE_URL)
    assert result.display_url == expected


def test_google_display_url_uses_first_usable_target_without_changing_output_url() -> None:
    html = """<div class="tF2Cxc">
      <a href="/url?url=https://www.bing.com/ck/a&amp;q=https://example.org/docs">
        <h3>Title</h3>
      </a><cite>other.org</cite>
    </div>"""
    (result,) = parse_google_html(html, PAGE_URL)
    assert result.url == "https://www.bing.com/ck/a"
    assert result.display_url == "example.org › docs"


@pytest.mark.parametrize(
    ("attribution", "expected_display"),
    [
        ("", ""),
        ('<span class="VuuXrf">Reddit</span>', ""),
        ("<cite>https://www.example.org › guides</cite>", "example.org › guides"),
    ],
)
def test_parse_google_html_unwraps_wrapped_links_fixture(
    attribution: str,
    expected_display: str,
) -> None:
    html = _load_fixture("wrapped-links.html").replace(
        "<h3>Plain relative link</h3>", f"<h3>Plain relative link</h3>{attribution}"
    )
    results = parse_google_html(html, PAGE_URL)

    assert [item.url for item in results] == [
        "https://target.test/unwrapped",
        "https://absolute.test/q",
        "https://www.google.com/goto?url=CAESabc",
        "https://www.google.com/relative/path?from=serp",
    ]
    assert results[-1].display_url == expected_display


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


@pytest.mark.parametrize(
    ("href", "expected_url", "expected_display"),
    [
        (
            "https://m.google.com/url?q=https%3A%2F%2Ftarget.test%2Fmobile",
            "https://target.test/mobile",
            "m.google.com › url",
        ),
        (
            "https://maps.google.co.jp/goto?url=https%3A%2F%2Ftarget.test%2Fmaps",
            "https://target.test/maps",
            "maps.google.co.jp › goto",
        ),
        (
            "//external.test/url?q=https%3A%2F%2Ftarget.test%2Fignored",
            "https://external.test/url?q=https%3A%2F%2Ftarget.test%2Fignored",
            "",
        ),
        (
            "https://google.zz/url?q=https://example.org/docs",
            "https://example.org/docs",
            "google.zz › url",
        ),
        (
            "https://google.google.com/url?q=https://example.org/docs",
            "https://example.org/docs",
            "google.google.com › url",
        ),
        (
            "https://google.co.jp/url?q=https://example.org/docs",
            "https://example.org/docs",
            "example.org › docs",
        ),
        (
            "https://www.google.com.au/url?q=https://example.org/docs",
            "https://example.org/docs",
            "example.org › docs",
        ),
    ],
)
def test_google_display_url_uses_original_href_before_output_url_normalization(
    href: str, expected_url: str, expected_display: str
) -> None:
    html = f'<div class="tF2Cxc"><a href="{href}"><h3>Title</h3></a></div>'

    assert parse_google_html(html, PAGE_URL) == [
        SearchResult(
            rank=1, url=expected_url, title="Title", snippet="", display_url=expected_display
        )
    ]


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


def test_parse_google_html_keeps_duplicates_within_the_first_ten_candidates() -> None:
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
    assert [item.title for item in results[:2]] == ["First", "Duplicate"]
    assert results[9].url == "https://dup.test/8"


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


def test_parse_google_html_adopts_video_rows_between_web_rows_in_page_order() -> None:
    results = parse_google_html(_load_fixture("video-rows.html"), PAGE_URL)

    assert [(item.rank, item.title) for item in results] == [
        (1, "Unlock the Power of Python's Asyncio: 7 Proven Tips for ..."),
        (2, "Python asyncio: Complete Guide to Asynchronous ..."),
        (3, "𝗔𝘀𝘆𝗻𝗰𝗶𝗼, 𝗔𝘄𝗮𝗶𝘁, 𝗘𝘃𝗲𝗻𝘁 𝗟𝗼𝗼𝗽"),
        (4, "https://docs.python.org/3.7/library/asyncio.html"),
    ]
    assert [(item.type, item.display_url) for item in results] == [
        ("organic", "medium.com"),
        ("organic", "docs.kanaries.net › topics › p..."),
        ("video", "youtube.com"),
        ("organic", "docs.python.org › library › a..."),
    ]
    assert results[2].snippet == (
        "Comments ; Python Tutorial: AsyncIO - Complete Guide to Asynchronous Programming "
        "with Animations. Corey Schafer · 218K views ; Python Asynchronous\xa0..."
    )


def test_parse_google_html_does_not_adopt_video_rows_when_no_web_rows_exist() -> None:
    html = """
      <div data-hveid="1">
        <div class="PmEWq wHYlTd Ww4FFb vt6azd" data-hveid="2">
          <a href="/goto?url=CAESvideo"><h3>Video only</h3></a>
          <div class="ITZIwc">Video description.</div>
        </div>
      </div>
      <div data-hveid="3" data-ved="3"><a href="https://broad.test/one"><h3>Broad row</h3></a></div>
    """

    results = parse_google_html(html, PAGE_URL)

    assert [item.title for item in results] == ["Broad row"]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.google.com/goto?url=CAESopaque&gsessionid=x", True),
        ("https://www.google.com/url?sa=t&url=CAESopaque&usg=y", True),
        ("https://www.google.com/goto?url=https%3A%2F%2Ftarget.test%2F", False),
        ("https://www.google.com/url?q=https://target.test/", False),
        ("https://www.google.com/search?q=opaque", False),
        ("https://example.test/goto?url=CAESopaque", False),
        ("https://target.test/page", False),
    ],
)
def test_is_opaque_google_redirect_detects_google_redirects_without_absolute_target(
    url: str, expected: bool
) -> None:
    assert is_opaque_google_redirect(url) is expected, f"url={url!r}"


class FakeResponse:
    def __init__(self, location: str | None, *, status: int = 302) -> None:
        self.status = status
        self.headers = {"location": location} if location is not None else {}


class FakeRequest:
    def __init__(self, outcomes: dict[str, list[FakeResponse | Exception]]) -> None:
        self.outcomes = outcomes
        self.calls: list[dict[str, Any]] = []

    async def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"url": url, **kwargs})
        outcome = self.outcomes[url].pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeContext:
    def __init__(self, request: FakeRequest) -> None:
        self.request = request


def _result(rank: int, url: str) -> SearchResult:
    return SearchResult(rank=rank, title=f"Result {rank}", url=url, snippet="")


OPAQUE_A = "https://www.google.com/goto?url=CAESa&gsessionid=g"
OPAQUE_B = "https://www.google.com/goto?url=CAESb&gsessionid=g"
DIRECT = "https://target.test/direct"


async def test_resolve_google_result_urls_replaces_opaque_links_with_redirect_location() -> None:
    request = FakeRequest(
        {
            OPAQUE_A: [FakeResponse("https://target.test/a")],
            OPAQUE_B: [FakeResponse("https://target.test/b")],
        }
    )
    results = [_result(1, OPAQUE_A), _result(2, DIRECT), _result(3, OPAQUE_B)]

    resolution = await resolve_google_result_urls(FakeContext(request), results)

    assert [(item.rank, item.url) for item in resolution.results] == [
        (1, "https://target.test/a"),
        (2, DIRECT),
        (3, "https://target.test/b"),
    ]
    assert resolution.warning is None
    assert [call["url"] for call in request.calls] == [OPAQUE_A, OPAQUE_B]


async def test_resolve_google_result_urls_requests_links_without_following_redirects() -> None:
    request = FakeRequest({OPAQUE_A: [FakeResponse("https://target.test/a")]})

    await resolve_google_result_urls(FakeContext(request), [_result(1, OPAQUE_A)])

    assert request.calls == [
        {"url": OPAQUE_A, "max_redirects": 0, "timeout": OPAQUE_LINK_REQUEST_TIMEOUT_MS}
    ]


async def test_resolve_google_result_urls_waits_the_specified_delay_before_retrying(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(google_module, "asyncio", SimpleNamespace(sleep=record_sleep))
    request = FakeRequest({OPAQUE_A: [FakeResponse(None), FakeResponse("https://target.test/a")]})

    await resolve_google_result_urls(FakeContext(request), [_result(1, OPAQUE_A)])

    assert sleeps == [6.0]


async def test_resolve_google_result_urls_skips_requests_when_no_link_is_opaque() -> None:
    request = FakeRequest({})
    results = [_result(1, DIRECT), _result(2, "https://www.google.com/url?q=https://target.test/")]

    resolution = await resolve_google_result_urls(FakeContext(request), results)

    assert resolution.results == results
    assert resolution.warning is None
    assert request.calls == []


async def test_resolve_google_result_urls_retries_once_after_delay_when_location_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(google_module, "OPAQUE_LINK_RETRY_DELAY_SEC", 0.0)
    request = FakeRequest({OPAQUE_A: [FakeResponse(None), FakeResponse("https://target.test/a")]})

    resolution = await resolve_google_result_urls(FakeContext(request), [_result(1, OPAQUE_A)])

    assert [item.url for item in resolution.results] == ["https://target.test/a"]
    assert resolution.warning is None
    assert len(request.calls) == 2


@pytest.mark.parametrize("status", [200, 299, 400])
async def test_resolve_google_result_urls_retries_non_redirect_even_with_location(
    status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(google_module, "OPAQUE_LINK_RETRY_DELAY_SEC", 0.0)
    request = FakeRequest(
        {OPAQUE_A: [FakeResponse("https://wrong.test/", status=status), FakeResponse(DIRECT)]}
    )

    resolution = await resolve_google_result_urls(FakeContext(request), [_result(1, OPAQUE_A)])

    assert [item.url for item in resolution.results] == [DIRECT]
    assert [call["url"] for call in request.calls] == [OPAQUE_A, OPAQUE_A]


@pytest.mark.parametrize(
    "second_response",
    [
        pytest.param(FakeResponse(None), id="no-location"),
        pytest.param(FakeResponse("https://wrong.test/", status=200), id="not-a-redirect"),
        pytest.param(FakeResponse("/relative/path"), id="relative-location"),
        pytest.param(FakeResponse("javascript:alert(1)"), id="javascript-location"),
    ],
)
async def test_resolve_google_result_urls_stops_requesting_opaque_links_after_failed_retry(
    second_response: FakeResponse, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(google_module, "OPAQUE_LINK_RETRY_DELAY_SEC", 0.0)
    request = FakeRequest(
        {
            OPAQUE_A: [FakeResponse(None), second_response],
            OPAQUE_B: [FakeResponse("https://target.test/b")],
        }
    )

    resolution = await resolve_google_result_urls(
        FakeContext(request), [_result(1, OPAQUE_A), _result(2, OPAQUE_B), _result(3, DIRECT)]
    )

    assert [item.url for item in resolution.results] == [DIRECT]
    assert resolution.warning is None
    assert request.calls == [
        {"url": OPAQUE_A, "max_redirects": 0, "timeout": OPAQUE_LINK_REQUEST_TIMEOUT_MS},
        {"url": OPAQUE_A, "max_redirects": 0, "timeout": OPAQUE_LINK_REQUEST_TIMEOUT_MS},
    ]


async def test_resolve_google_result_urls_drops_link_when_every_request_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(google_module, "OPAQUE_LINK_RETRY_DELAY_SEC", 0.0)
    request = FakeRequest(
        {OPAQUE_A: [PlaywrightError("Timeout 15000ms exceeded"), PlaywrightError("boom")]}
    )

    resolution = await resolve_google_result_urls(FakeContext(request), [_result(1, OPAQUE_A)])

    assert resolution.results == []
    assert resolution.warning is None
    assert len(request.calls) == 2


async def test_resolve_google_result_urls_warns_and_keeps_resolved_links_when_resolution_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(google_module, "OPAQUE_LINK_RETRY_DELAY_SEC", 0.0)
    request = FakeRequest(
        {
            OPAQUE_A: [FakeResponse("https://target.test/a")],
            OPAQUE_B: [RuntimeError("request context\nclosed")],
        }
    )
    results = [_result(1, OPAQUE_A), _result(2, OPAQUE_B), _result(3, DIRECT)]

    resolution = await resolve_google_result_urls(FakeContext(request), results)

    assert [item.url for item in resolution.results] == ["https://target.test/a", DIRECT]
    assert resolution.warning == "request context\nclosed"
    assert [call["url"] for call in request.calls] == [OPAQUE_A, OPAQUE_B]
