from pathlib import Path

import pytest

from stealthweb.engines.common import SearchResult
from stealthweb.engines.duck import (
    DUCK_READY_SELECTORS,
    build_duck_url,
    parse_duck_html,
)

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "duck"


def _load_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def test_duck_ready_selectors_cover_modern_and_legacy_organic_containers() -> None:
    assert DUCK_READY_SELECTORS == (
        "article[data-testid='result']",
        "div[data-testid='result']",
        "li[data-layout='organic']",
        "div.result",
    )


def test_parse_duck_html_extracts_organic_rows_and_omits_missing_snippet() -> None:
    results = parse_duck_html(_load_fixture("results.html"))
    assert results[0].display_url == "example.test › one"
    assert results[0].type == "organic"

    assert results == [
        SearchResult(
            rank=1,
            url="https://example.test/one",
            title="First & leading result",
            snippet="First snippet with extra spaces.",
        ),
        SearchResult(
            rank=2,
            url="https://example.test/two",
            title="Second result",
            snippet="Second snippet.",
        ),
        SearchResult(
            rank=3,
            url="https://example.test/three",
            title="Third result",
            snippet="",
        ),
    ]


def test_parse_duck_html_skips_invalid_rows_and_keeps_plain_relative_href() -> None:
    results = parse_duck_html(_load_fixture("skipped-rows.html"))
    assert results[0].display_url == ""

    assert results == [
        SearchResult(
            rank=1,
            url="/relative/target",
            title="Relative href kept as-is",
            snippet="Non-redirect relative href is kept unchanged.",
        )
    ]


def test_parse_duck_html_drops_ad_badge_and_yjs_rows() -> None:
    results = parse_duck_html(_load_fixture("ads.html"))

    assert [item.url for item in results] == [
        "https://example.test/organic-one",
        "https://example.test/organic-two",
    ]


@pytest.mark.parametrize(
    "ad_row",
    [
        """<article data-testid="result"><h2><a href="https://plain.test/ad-badge">Ad badge</a></h2>
          <span data-testid="ad-badge">Ad</span></article>""",
        """<div class="result result--ad"><h2><a class="result__a" href="https://plain.test/ad-class">Ad class</a></h2></div>""",
        """<article data-testid="ad"><h2><a href="https://plain.test/ad-testid">Ad testid</a></h2></article>""",
        """<article data-testid="result"><h2><a href="https://ads.test/">Ad</a></h2><span class="ad-badge">Ad</span></article>""",
        """<article data-testid="result" class="ad-badge"><h2><a href="https://ads.test/">Ad</a></h2></article>""",
        """<li data-layout="organic"><article data-testid="ad"><h2><a href="https://ads.test/">Ad</a></h2></article></li>""",
        """<li data-layout="organic"><div class="result result--ad"><h2><a href="https://ads.test/">Ad</a></h2></div></li>""",
        """<li data-layout="organic result--ad"><h2><a href="https://ads.test/">Ad</a></h2></li>""",
        """<li data-layout="ad"><h2><a href="https://ads.test/">Ad</a></h2></li>""",
        """<div class="result"><ul><li data-layout="ad"><h2><a href="https://ad.test">Ad</a></h2></li></ul></div>""",
        """<article data-testid="ad"><div class="result"><h2><a href="https://ad.test">Ad</a></h2></div></article>""",
        """<div data-layout="ad"><article data-testid="result"><h2><a href="https://ad.test">Ad</a></h2></article></div>""",
    ],
)
def test_parse_duck_html_drops_rows_with_ad_markers(ad_row: str) -> None:
    html = f"""{ad_row}
      <article data-testid="result"><h2><a data-testid="result-title-a" href="https://plain.test/organic">Organic</a></h2></article>"""

    assert [item.url for item in parse_duck_html(html)] == ["https://plain.test/organic"]


def test_parse_duck_html_skips_rows_with_malformed_hrefs_and_keeps_other_rows() -> None:
    html = """<article data-testid="result">
      <h2><a href="https://[invalid">Broken</a></h2>
    </article>
    <article data-testid="result">
      <h2><a href="https://plain.test/one">Kept</a></h2>
    </article>"""

    assert [item.url for item in parse_duck_html(html)] == ["https://plain.test/one"]


def test_parse_duck_html_drops_percent_encoded_yjs_ad_link() -> None:
    html = """<article data-testid="result">
      <h2><a href="https://duckduckgo.com/%79.js?ad_domain=ads.test">Unmarked ad</a></h2>
    </article>"""

    assert parse_duck_html(html) == []


def test_parse_duck_html_unwraps_uddg_redirects_and_keeps_direct_links() -> None:
    results = parse_duck_html(_load_fixture("redirect-links.html"))

    assert [item.url for item in results] == [
        "https://example.test/target?id=42",
        "https://example.test/relative-target",
        "https://example.test/direct",
    ]
    assert results[1].display_url == "example.test › relative-target"


@pytest.mark.parametrize(
    "href",
    [
        "https://www.google.com/url?q=https%3A%2F%2Fexample.org%2Fdocs",
        "https://www.google.com/goto?url=https%3A%2F%2Fexample.org%2Fdocs&q=https://other.org/",
        "https://google.com/aclk?url=opaque&q=https://www.bing.com/ck/a&adurl=https://example.org/docs",
        "https://google.zz/url?q=https://example.org/docs",
    ],
)
def test_duck_google_redirect_changes_only_the_display_url(href: str) -> None:
    html = f"""<article data-testid="result">
      <h2><a href="{href}">Wrapped result</a></h2>
    </article>"""
    (result,) = parse_duck_html(html)
    assert result.url == href
    assert result.display_url == "example.org › docs"


def test_parse_duck_html_unwraps_percent_encoded_redirect_path() -> None:
    html = """<article data-testid="result">
      <h2><a href="/%6C%2F?uddg=https%3A%2F%2Fexample.test%2Ftarget">Wrapped result</a></h2>
    </article>"""

    assert parse_duck_html(html) == [
        SearchResult(rank=1, url="https://example.test/target", title="Wrapped result", snippet="")
    ]


@pytest.mark.parametrize("path", ["/l/%ZZ", "/l/%FF"])
def test_parse_duck_html_keeps_original_href_when_redirect_path_cannot_be_decoded(
    path: str,
) -> None:
    href = f"https://duckduckgo.com{path}?uddg=https%3A%2F%2Fexample.test%2Ftarget"
    html = f"""<article data-testid="result">
      <h2><a href="{href}">Result with an undecodable path</a></h2>
    </article>"""

    assert parse_duck_html(html) == [
        SearchResult(rank=1, url=href, title="Result with an undecodable path", snippet="")
    ], f"path={path!r}"


def test_parse_duck_html_normalizes_nel_and_preserves_bom() -> None:
    html = """<article data-testid="result">
      <h2><a href="https://example.test/space">Alpha\u0085Beta\ufeffGamma</a></h2>
      <div data-result="snippet">One\u0085Two\ufeffThree</div>
    </article>"""

    assert parse_duck_html(html) == [
        SearchResult(
            rank=1,
            url="https://example.test/space",
            title="Alpha Beta\ufeffGamma",
            snippet="One Two\ufeffThree",
        )
    ]


def test_parse_duck_html_falls_back_to_legacy_selectors() -> None:
    results = parse_duck_html(_load_fixture("legacy-results.html"))

    assert [item.url for item in results] == ["https://legacy.test/one", "https://legacy.test/two"]
    assert results == [
        SearchResult(
            rank=1,
            url="https://legacy.test/one",
            title="Legacy first",
            snippet="Legacy snippet one.",
        ),
        SearchResult(
            rank=2,
            url="https://legacy.test/two",
            title="Legacy second",
            snippet="Legacy snippet two.",
        ),
    ]


def test_parse_duck_html_returns_empty_when_no_results_marker_is_present() -> None:
    assert parse_duck_html(_load_fixture("no-results-with-card.html")) == []
    assert parse_duck_html(_load_fixture("no-results.html")) == []


def test_parse_duck_html_returns_empty_for_captcha_fixture() -> None:
    assert parse_duck_html(_load_fixture("captcha.html")) == []


def test_parse_duck_html_deduplicates_urls_and_limits_to_ten() -> None:
    cards = [
        '<article data-testid="result"><h2><a data-testid="result-title-a" href="https://dup.test/0">First</a></h2></article>',
        '<article data-testid="result"><h2><a data-testid="result-title-a" href="https://dup.test/0">Duplicate</a></h2></article>',
        *[
            f'<article data-testid="result"><h2><a data-testid="result-title-a" href="https://dup.test/{index}">Row {index}</a></h2></article>'
            for index in range(1, 13)
        ],
    ]
    html = f"<html><body>{''.join(cards)}</body></html>"

    results = parse_duck_html(html)

    assert len(results) == 10
    assert [item.rank for item in results] == list(range(1, 11))
    assert results[0].title == "First"
    assert results[9].url == "https://dup.test/9"


def test_build_duck_url_encodes_query() -> None:
    assert build_duck_url("weather tokyo") == "https://duckduckgo.com/?ia=web&q=weather+tokyo&t=h"
    assert build_duck_url("rust & borrow") == "https://duckduckgo.com/?ia=web&q=rust+%26+borrow&t=h"
    assert build_duck_url("型システム type") == (
        "https://duckduckgo.com/?ia=web&q=%E5%9E%8B%E3%82%B7%E3%82%B9%E3%83%86%E3%83%A0+type&t=h"
    )
    assert build_duck_url("a  b") == "https://duckduckgo.com/?ia=web&q=a++b&t=h"
    assert build_duck_url("   ") == "https://duckduckgo.com/?ia=web&q=+++&t=h"


@pytest.mark.parametrize(
    ("lang", "expected_kl"),
    [
        ("en", "us-en"),
        ("de", "de-de"),
        ("fr", "fr-fr"),
        ("es", "es-es"),
        ("it", "it-it"),
        ("nl", "nl-nl"),
        ("pt", "pt-pt"),
        ("ru", "ru-ru"),
        ("pl", "pl-pl"),
        ("cs", "cz-cs"),
        ("sk", "sk-sk"),
        ("hu", "hu-hu"),
        ("ro", "ro-ro"),
        ("da", "dk-da"),
        ("sv", "se-sv"),
        ("no", "no-no"),
        ("fi", "fi-fi"),
        ("tr", "tr-tr"),
        ("el", "gr-el"),
        ("he", "il-he"),
        ("ar", "xa-ar"),
        ("zh", "cn-zh"),
        ("ja", "jp-ja"),
        ("ko", "kr-ko"),
        ("JA", "jp-ja"),
    ],
)
def test_build_duck_url_sets_kl_for_all_24_mapped_languages(
    lang: str,
    expected_kl: str,
) -> None:
    url = build_duck_url("weather", lang=lang)

    assert url == f"https://duckduckgo.com/?ia=web&kl={expected_kl}&q=weather&t=h", f"lang={lang!r}"


@pytest.mark.parametrize("lang", ["xx", "uk", "   ", "", None])
def test_build_duck_url_omits_kl_for_unmapped_or_empty_language(lang: str | None) -> None:
    url = build_duck_url("weather", lang=lang)

    assert url == "https://duckduckgo.com/?ia=web&q=weather&t=h", f"lang={lang!r}"


def test_build_duck_url_rejects_empty_query() -> None:
    with pytest.raises(ValueError, match="empty query"):
        build_duck_url("")
